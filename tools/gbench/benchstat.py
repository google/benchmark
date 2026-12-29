"""Benchstat-style per-metric benchmark comparison tables and unit tests."""

import copy
import enum
import io
import json
import math
import os
import sys
import textwrap
import unittest
import unittest.mock
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TextIO

import numpy as np
from scipy import stats

from gbench import report

# One entry of the "benchmarks" list of a results file.
_Run = dict[str, Any]


class _SkipReason(enum.Enum):
    """Why a benchmark that both inputs have is not compared.

    The value is the text printed in the "Not compared" notice.
    """

    SKIPPED_OR_FAILED = "skipped or failed"
    NO_MEDIAN_AGGREGATE = "no median aggregate"
    TIME_UNITS_DIFFER = "time units differ"


@dataclass(frozen=True)
class _Footnote:
    """A note printed under a table; rows refer to it by a superscript."""

    lines: tuple[str, ...]


@dataclass(frozen=True)
class _InputState:
    """The usable runs of one benchmark in one input."""

    runs: tuple[_Run, ...]
    skip_reason: _SkipReason | None


# Confidence level for binomial median intervals; fewer than 6 values fall
# back to sample min-max because the 95% two-sided tail indices go out of range.
_CONFIDENCE = 0.95

_MEDIAN_AGGREGATE_FOOTNOTE = _Footnote(
    lines=(
        "At least one input has only the aggregates of this benchmark:"
        " its median",
        "aggregate is used (no ±), and there is no U test.",
    )
)
_GEOMEAN_VALUES_FOOTNOTE = _Footnote(
    lines=("values must be >0 to compute geomean",)
)
_GEOMEAN_RATIOS_FOOTNOTE = _Footnote(
    lines=("new / old must be >0 to compute geomean",)
)
# Footnotes with empty lines are omitted under tables and explained by a
# post-table notice instead.
_LOST_MEMORY_FOOTNOTE = _Footnote(lines=())

_MEMORY_METRICS: tuple[tuple[str, str], ...] = (
    ("allocs/op", "allocs_per_iter"),
    ("peak-mem(B)", "max_bytes_used"),
)

# Built-in numeric JSON fields that must not be treated as user counters.
_NON_COUNTER_FIELDS: frozenset[str] = frozenset(
    (
        "family_index",
        "per_family_instance_index",
        "repetitions",
        "repetition_index",
        "threads",
        "iterations",
        "real_time",
        "cpu_time",
        "cpu_coefficient",
        "real_coefficient",
        "rms",
        "memory_iterations",
        "allocs_per_iter",
        "max_bytes_used",
        "total_allocated_bytes",
        "net_heap_growth",
    )
)

_SUPERSCRIPT_DIGITS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_SUBUNIT_SCALES: tuple[tuple[str, float], ...] = (
    ("a", 1e18),
    ("f", 1e15),
    ("p", 1e12),
    ("n", 1e9),
    ("u", 1e6),
    ("m", 1e3),
)
_LARGE_SUFFIXES: tuple[str, ...] = ("", "K", "M", "G", "T", "P", "E")
_MIN_DELTA_WIDTH = len("+100.00%")


@dataclass(frozen=True)
class _PreparedPair:
    """One benchmark that is compared, with the runs of each input."""

    name: str
    baseline_runs: tuple[_Run, ...]
    contender_runs: tuple[_Run, ...]
    has_stand_in: bool
    lost_memory_metrics: tuple[str, ...]

    @property
    def footnotes(self) -> tuple[_Footnote, ...]:
        """Return the footnotes attached to every row of this pair."""
        notes: list[_Footnote] = []
        if self.has_stand_in:
            notes.append(_MEDIAN_AGGREGATE_FOOTNOTE)
        if self.lost_memory_metrics:
            notes.append(_LOST_MEMORY_FOOTNOTE)
        return tuple(notes)


@dataclass(frozen=True)
class _PairingResult:
    """Paired comparable benchmarks, per-input states, and skip reasons."""

    pairs: tuple[_PreparedPair, ...]
    baseline_states: dict[str, _InputState]
    contender_states: dict[str, _InputState]
    pair_skip_reasons: dict[str, _SkipReason]


@dataclass(frozen=True)
class _MetricSpec:
    """One table of the report: its title, values and number format."""

    title: str
    extract: Callable[[_Run], float | None]
    format_value: Callable[[float], str]


@dataclass(frozen=True)
class _ColumnWidths:
    """Column widths for rendering a single metric table."""

    name: int
    value: int
    delta: int


@dataclass(frozen=True)
class _SideSummary:
    """The value of one input in a row: median, spread and sample size."""

    value: float
    spread: str | None
    count: int


@dataclass(frozen=True)
class _VsBaseResult:
    """Formatted 'vs base' cell text, sample info, and color change ratio."""

    delta_text: str
    sample_info: str
    change_ratio: float | None


@dataclass(frozen=True)
class _TableRow:
    """One printed line of a table: a benchmark, or the geomean."""

    name: str
    baseline_value: float | None
    contender_value: float | None
    baseline_cell: str
    contender_cell: str
    delta_text: str
    change_ratio: float | None
    sample_info: str
    # Printed in place of baseline_cell when the baseline has no value.
    baseline_cell_footnote: _Footnote | None = None
    trailing_footnotes: tuple[_Footnote, ...] = ()


def _decimal_digits(magnitude: float) -> int:
    """Return decimal digit count for four significant digits in [1, 1000)."""
    if round(magnitude, 3) < 10:
        return 3
    if round(magnitude, 2) < 100:
        return 2
    return 1


def _normalize_zero(value: float) -> float:
    """Normalize -0.0 to 0.0 so zero never formats with a negative sign."""
    return 0.0 if value == 0.0 else value


def _format_subunit(value: float) -> str | None:
    """Format 0 < |value| < 1 with SI sub-unit prefixes, or None if >= 1."""
    for unit, scale in _SUBUNIT_SCALES:
        scaled = value * scale
        digits = _decimal_digits(abs(scaled))
        # Promote to the next larger prefix when rounding hits 1000.
        if round(abs(scaled), digits) < 1000:
            return f"{scaled:.{digits}f}{unit}"
    return None


def format_with_suffix(value: float) -> str:
    """Format a finite number with four significant digits and an SI suffix.

    Precondition: value is finite (not NaN or infinite). Values with
    0 < |value| < 1 use sub-unit SI prefixes (a, f, p, n, u, m), clamping below
    1e-18 at 'a' and promoting to unscaled when rounding reaches 1000m.

    Args:
        value: Finite numeric value to format.

    Returns:
        Formatted string with an SI suffix.
    """
    value = _normalize_zero(value)
    magnitude = abs(value)
    if 0.0 < magnitude < 1.0:
        subunit = _format_subunit(value)
        if subunit is not None:
            return subunit
    suffix_index = 0
    while (
        round(magnitude, _decimal_digits(magnitude)) >= 1000.0
        and suffix_index < len(_LARGE_SUFFIXES) - 1
    ):
        magnitude /= 1000.0
        value /= 1000.0
        suffix_index += 1
    return (
        f"{value:.{_decimal_digits(magnitude)}f}{_LARGE_SUFFIXES[suffix_index]}"
    )


def format_time_s(seconds: float) -> str:
    """Format a finite duration in seconds using SI time units.

    Precondition: seconds is finite (not NaN or infinite).

    Args:
        seconds: Finite duration in seconds.

    Returns:
        Formatted duration string with unit (ns, us, ms, or s).
    """
    seconds = _normalize_zero(seconds)
    for unit, per_second in (("ns", 1e9), ("us", 1e6), ("ms", 1e3)):
        scaled = seconds * per_second
        digits = _decimal_digits(abs(scaled))
        if round(abs(scaled), digits) < 1000:
            return f"{scaled:.{digits}f}{unit}"
    return f"{seconds:.{_decimal_digits(abs(seconds))}f}s"


def summarize_sample(values: Sequence[float]) -> tuple[float, str | None]:
    """Compute sample median and relative 95% confidence-interval spread.

    Uses a non-parametric binomial quantile CI around the median for n >= 6,
    falling back to the sample min-max spread when 2 <= n <= 5 (matching Go
    benchstat).

    Args:
        values: Non-empty sequence of numeric sample values.

    Returns:
        Tuple of (median, spread_pct_str), where spread_pct_str is None for
        n == 1 or '?' when the interval crosses or touches zero with
        median != 0.

    Raises:
        ValueError: If values is empty.
    """
    if not values:
        raise ValueError("values must not be empty")
    sorted_values = sorted(values)
    count = len(sorted_values)
    median = float(np.median(sorted_values))
    if count < 2:
        return median, None
    tail = (1.0 - _CONFIDENCE) / 2.0
    lower_index = int(stats.binom.ppf(tail, count, 0.5)) - 1
    upper_index = int(stats.binom.isf(tail, count, 0.5))
    # Fall back to min-max bounds when n < 6 puts binomial tail indices OOB.
    if lower_index < 0 or upper_index >= count:
        lower, upper = sorted_values[0], sorted_values[-1]
    else:
        lower, upper = sorted_values[lower_index], sorted_values[upper_index]
    if median == 0.0:
        return median, ("0%" if lower == upper == 0.0 else "?")
    # Intervals touching or crossing zero have undefined relative spread.
    if lower * median <= 0.0 or upper * median <= 0.0:
        return median, "?"
    relative_spread = max(
        (upper - median) / abs(median), (median - lower) / abs(median)
    )
    return median, f"{100.0 * relative_spread:.0f}%"


def _is_skipped_or_failed(entry: _Run) -> bool:
    """Return True if a benchmark entry was skipped or errored."""
    return bool(
        entry.get("skipped", False) or entry.get("error_occurred", False)
    )


def _is_recognized_aggregate(entry: _Run) -> bool:
    """Return True if entry is an aggregate named '<bench>_<aggregate_name>'."""
    aggregate_name = entry.get("aggregate_name")
    # Aggregates from older binaries without aggregate_name are left standalone.
    return (
        entry.get("run_type") == "aggregate"
        and aggregate_name is not None
        and entry["name"].endswith(f"_{aggregate_name}")
    )


def _benchmark_name(entry: _Run) -> str | None:
    """Return canonical benchmark name, or None for entries without times.

    Entries without times, such as BigO and RMS complexity records, are
    ignored. Aggregates without a recognized aggregate_name count as a
    benchmark of their own.
    """
    if not report.is_potentially_comparable_benchmark(entry):
        return None
    if _is_recognized_aggregate(entry):
        return entry["name"].removesuffix(f"_{entry['aggregate_name']}")
    return entry["name"]


def _is_usable_median_aggregate(entry: _Run) -> bool:
    """Return True if entry is a valid median aggregate stand-in.

    A usable median aggregate summarizes times or counters (not percentages)
    and stores the summarized repetition count in its 'iterations' field.
    """
    iterations = entry.get("iterations")
    return (
        _is_recognized_aggregate(entry)
        and entry["aggregate_name"] == "median"
        and entry.get("aggregate_unit") != "percentage"
        and not _is_skipped_or_failed(entry)
        and isinstance(iterations, int)
        and iterations >= 1
    )


def _choose_runs(
    name: str, entries: Sequence[_Run]
) -> tuple[tuple[_Run, ...], _SkipReason | None]:
    """Select kept repetitions or the first usable median aggregate."""
    repetitions = tuple(
        entry for entry in entries if entry.get("run_type") != "aggregate"
    )
    kept = tuple(
        entry for entry in repetitions if not _is_skipped_or_failed(entry)
    )
    if kept:
        return kept, None
    for entry in entries:
        if _is_usable_median_aggregate(entry):
            # Shallow copy avoids mutating the caller's input dictionary.
            return (dict(entry, name=name),), None
    if repetitions:
        return (), _SkipReason.SKIPPED_OR_FAILED
    return (), _SkipReason.NO_MEDIAN_AGGREGATE


def _prepare_input(results: Mapping[str, Any]) -> dict[str, _InputState]:
    """Group benchmark entries once and select comparable runs per name."""
    grouped: dict[str, list[_Run]] = {}
    for entry in results["benchmarks"]:
        name = _benchmark_name(entry)
        if name is not None:
            grouped.setdefault(name, []).append(entry)
    states: dict[str, _InputState] = {}
    for name, entries in grouped.items():
        runs, skip_reason = _choose_runs(name, entries)
        states[name] = _InputState(runs=runs, skip_reason=skip_reason)
    return states


def _is_stand_in(run: _Run) -> bool:
    """Return True if run is a median aggregate rather than a repetition."""
    return run.get("run_type") == "aggregate"


def _stand_in(runs: Sequence[_Run]) -> _Run | None:
    """Return the aggregate run if this side uses a median stand-in, else None.

    Invariant: a side's runs are either all individual repetitions or exactly
    one median aggregate standing in for them.
    """
    if runs and _is_stand_in(runs[0]):
        return runs[0]
    return None


def _aggregate_lacks_metric(
    runs: Sequence[_Run], other_runs: Sequence[_Run], field: str
) -> bool:
    """Return True if runs is a stand-in missing a metric other_runs has."""
    stand_in = _stand_in(runs)
    if stand_in is None or stand_in.get(field) is not None:
        return False
    return any(
        not _is_stand_in(run) and run.get(field) is not None
        for run in other_runs
    )


def _lost_memory_metrics(
    baseline_runs: Sequence[_Run], contender_runs: Sequence[_Run]
) -> tuple[str, ...]:
    """Return titles of memory metrics lost when one side uses an aggregate."""
    return tuple(
        title
        for title, field in _MEMORY_METRICS
        if _aggregate_lacks_metric(baseline_runs, contender_runs, field)
        or _aggregate_lacks_metric(contender_runs, baseline_runs, field)
    )


def _pair_benchmarks(
    baseline: Mapping[str, Any], contender: Mapping[str, Any]
) -> _PairingResult:
    """Pair comparable benchmarks in baseline order and collect skip reasons."""
    baseline_states = _prepare_input(baseline)
    contender_states = _prepare_input(contender)
    pairs: list[_PreparedPair] = []
    pair_skip_reasons: dict[str, _SkipReason] = {}
    for name, baseline_state in baseline_states.items():
        contender_state = contender_states.get(name)
        if (
            contender_state is None
            or not baseline_state.runs
            or not contender_state.runs
        ):
            continue
        # Match baseline's first kept entry time_unit, mirroring report.py.
        time_unit = baseline_state.runs[0]["time_unit"]
        baseline_runs = tuple(
            run for run in baseline_state.runs if run["time_unit"] == time_unit
        )
        contender_runs = tuple(
            run for run in contender_state.runs if run["time_unit"] == time_unit
        )
        if not baseline_runs or not contender_runs:
            pair_skip_reasons[name] = _SkipReason.TIME_UNITS_DIFFER
            continue
        has_stand_in = (
            _stand_in(baseline_runs) is not None
            or _stand_in(contender_runs) is not None
        )
        pairs.append(
            _PreparedPair(
                name=name,
                baseline_runs=baseline_runs,
                contender_runs=contender_runs,
                has_stand_in=has_stand_in,
                lost_memory_metrics=_lost_memory_metrics(
                    baseline_runs, contender_runs
                ),
            )
        )
    return _PairingResult(
        pairs=tuple(pairs),
        baseline_states=baseline_states,
        contender_states=contender_states,
        pair_skip_reasons=pair_skip_reasons,
    )


def _format_skip_reason(
    baseline_reason: _SkipReason | None,
    contender_reason: _SkipReason | None,
) -> str:
    """Format single-side or combined per-input skip reasons."""
    if (
        baseline_reason is not None
        and contender_reason is not None
        and baseline_reason is not contender_reason
    ):
        return (
            f"baseline: {baseline_reason.value};"
            f" contender: {contender_reason.value}"
        )
    reason = (
        baseline_reason if baseline_reason is not None else contender_reason
    )
    assert reason is not None
    return reason.value


def _list_not_compared(pairing: _PairingResult) -> list[tuple[str, str]]:
    """Return common benchmarks that could not be compared and their reasons."""
    not_compared: list[tuple[str, str]] = []
    for name, baseline_state in pairing.baseline_states.items():
        contender_state = pairing.contender_states.get(name)
        if contender_state is None:
            continue
        pair_reason = pairing.pair_skip_reasons.get(name)
        if pair_reason is not None:
            not_compared.append((name, pair_reason.value))
            continue
        baseline_reason = baseline_state.skip_reason
        contender_reason = contender_state.skip_reason
        if baseline_reason is not None or contender_reason is not None:
            not_compared.append(
                (name, _format_skip_reason(baseline_reason, contender_reason))
            )
    return not_compared


def _list_partly_compared(pairing: _PairingResult) -> list[str]:
    """Return paired benchmarks that dropped repetitions due to time units."""
    return [
        pair.name
        for pair in pairing.pairs
        if len(pair.baseline_runs)
        < len(pairing.baseline_states[pair.name].runs)
        or len(pair.contender_runs)
        < len(pairing.contender_states[pair.name].runs)
    ]


def _finite_or_zero(value: float) -> float:
    """Return value as float, replacing NaN or +/-inf with 0.0."""
    return value if math.isfinite(value) else 0.0


def _extract_metric_values(
    runs: Sequence[_Run],
    extractor: Callable[[_Run], float | None],
) -> list[float]:
    """Extract finite-normalized metric values across runs, skipping None."""
    values: list[float] = []
    for run in runs:
        extracted = extractor(run)
        if extracted is not None:
            values.append(_finite_or_zero(extracted))
    return values


def _summarize_side(
    runs: Sequence[_Run], values: Sequence[float]
) -> _SideSummary:
    """Summarize one side's runs into median, spread, and sample size.

    For a median aggregate stand-in, the repetition count comes from its
    'iterations' field.
    """
    stand_in = _stand_in(runs)
    if stand_in is not None:
        return _SideSummary(
            value=values[0], spread=None, count=stand_in["iterations"]
        )
    median, spread = summarize_sample(values)
    return _SideSummary(value=median, spread=spread, count=len(values))


def _format_cell(
    value: float,
    spread: str | None,
    format_value: Callable[[float], str],
) -> str:
    """Format one value cell with its optional relative spread."""
    formatted = format_value(value)
    return f"{formatted} ± {spread}" if spread else formatted


def _format_delta_pct(change: float) -> tuple[str, float]:
    """Format relative change and return (delta_text, color_change_ratio)."""
    formatted = f"{change:+.2%}"
    if formatted in ("+0.00%", "-0.00%"):
        return "0.00%", 0.0
    return formatted, change


def _format_change_delta(
    baseline_value: float, contender_value: float
) -> tuple[str, float | None]:
    """Format delta text and color ratio for two summary values."""
    if baseline_value == contender_value:
        return "0.00%", 0.0
    if baseline_value == 0.0:
        return "?", None
    return _format_delta_pct(
        report.calculate_change(baseline_value, contender_value)
    )


def _format_vs_base(
    baseline_value: float,
    contender_value: float,
    baseline_values: Sequence[float],
    contender_values: Sequence[float],
    baseline_count: int,
    contender_count: int,
    utest: bool,
    utest_alpha: float,
) -> _VsBaseResult:
    """Format 'vs base' delta, sample info, and color change ratio."""
    sample_info = (
        f"n={baseline_count}"
        if baseline_count == contender_count
        else f"n={baseline_count}+{contender_count}"
    )
    delta_text: str | None = None
    change_ratio: float | None = None
    if (
        utest
        and min(len(baseline_values), len(contender_values))
        >= report.UTEST_MIN_REPETITIONS
    ):
        p_value = float(
            stats.mannwhitneyu(
                baseline_values, contender_values, alternative="two-sided"
            ).pvalue
        )
        # Some scipy versions return NaN when all samples are identical.
        if math.isnan(p_value):
            p_value = 1.0
        sample_info = f"p={p_value:.3f} {sample_info}"
        if p_value >= utest_alpha:
            delta_text = "~"
    if delta_text is None:
        delta_text, change_ratio = _format_change_delta(
            baseline_value, contender_value
        )
    return _VsBaseResult(
        delta_text=delta_text,
        sample_info=f"({sample_info})",
        change_ratio=change_ratio,
    )


def _collect_rows(
    pairs: Sequence[_PreparedPair],
    spec: _MetricSpec,
    utest: bool,
    utest_alpha: float,
) -> list[_TableRow]:
    """Build formatted table rows for one metric across all paired runs."""
    rows: list[_TableRow] = []
    for pair in pairs:
        baseline_values = _extract_metric_values(
            pair.baseline_runs, spec.extract
        )
        contender_values = _extract_metric_values(
            pair.contender_runs, spec.extract
        )
        if not baseline_values or not contender_values:
            continue
        baseline_summary = _summarize_side(pair.baseline_runs, baseline_values)
        contender_summary = _summarize_side(
            pair.contender_runs, contender_values
        )
        # U test is skipped when either side only has a median aggregate.
        may_utest = utest and not pair.has_stand_in
        vs_base = _format_vs_base(
            baseline_summary.value,
            contender_summary.value,
            baseline_values,
            contender_values,
            baseline_summary.count,
            contender_summary.count,
            may_utest,
            utest_alpha,
        )
        rows.append(
            _TableRow(
                name=pair.name,
                baseline_value=baseline_summary.value,
                contender_value=contender_summary.value,
                baseline_cell=_format_cell(
                    baseline_summary.value,
                    baseline_summary.spread,
                    spec.format_value,
                ),
                contender_cell=_format_cell(
                    contender_summary.value,
                    contender_summary.spread,
                    spec.format_value,
                ),
                delta_text=vs_base.delta_text,
                change_ratio=vs_base.change_ratio,
                sample_info=vs_base.sample_info,
                trailing_footnotes=pair.footnotes,
            )
        )
    return rows


def _geomean(values: Sequence[float]) -> float | None:
    """Return geometric mean of values, or None if any value is <= 0."""
    return float(stats.gmean(values)) if min(values) > 0.0 else None


def _geomean_change(
    values: Sequence[tuple[float, float]],
) -> tuple[float | None, tuple[_Footnote, ...]]:
    """Return geomean relative change and any explanatory footnotes."""
    if any(
        baseline == 0.0 and contender != 0.0 for baseline, contender in values
    ):
        # Change from zero is undefined (matching Go benchstat, no footnote).
        return None, ()
    # Two equal values, including 0/0, represent an unchanged ratio of 1.0.
    ratios = [
        1.0 if baseline == contender else contender / baseline
        for baseline, contender in values
    ]
    if min(ratios) <= 0.0:
        return None, (_GEOMEAN_RATIOS_FOOTNOTE,)
    return float(stats.gmean(ratios)) - 1.0, ()


def _format_geomean_row(
    values: Sequence[tuple[float, float]],
    format_value: Callable[[float], str],
) -> _TableRow:
    """Build the summary geomean row for a multi-row table."""
    baseline_geomean = _geomean([baseline for baseline, _ in values])
    contender_geomean = _geomean([contender for _, contender in values])
    change, trailing_footnotes = _geomean_change(values)
    baseline_cell_footnote = (
        _GEOMEAN_VALUES_FOOTNOTE if baseline_geomean is None else None
    )
    if contender_geomean is None:
        trailing_footnotes = (_GEOMEAN_VALUES_FOOTNOTE, *trailing_footnotes)
    if change is None:
        delta_text, change_ratio = "?", None
    else:
        delta_text, change_ratio = _format_delta_pct(change)
    return _TableRow(
        name="geomean",
        baseline_value=baseline_geomean,
        contender_value=contender_geomean,
        baseline_cell=(
            "" if baseline_geomean is None else format_value(baseline_geomean)
        ),
        contender_cell=(
            "" if contender_geomean is None else format_value(contender_geomean)
        ),
        delta_text=delta_text,
        change_ratio=change_ratio,
        sample_info="",
        baseline_cell_footnote=baseline_cell_footnote,
        trailing_footnotes=trailing_footnotes,
    )


def _number_footnotes(footnotes: Iterable[_Footnote]) -> dict[_Footnote, str]:
    """Assign superscript numbers to footnotes in order of first appearance."""
    return {
        footnote: str(number).translate(_SUPERSCRIPT_DIGITS)
        for number, footnote in enumerate(dict.fromkeys(footnotes), start=1)
    }


def _format_footnotes(numbers: Mapping[_Footnote, str]) -> list[str]:
    """Format footnote lines for a table in order of their superscripts."""
    lines: list[str] = []
    for footnote, number in numbers.items():
        if not footnote.lines:
            continue
        lines.append(f"{number} {footnote.lines[0]}")
        lines.extend(f"  {continuation}" for continuation in footnote.lines[1:])
    return lines


def _align_and_color(
    text: str,
    width: int,
    color: report.BenchmarkColor,
    align: str = ">",
) -> str:
    """Align text to width and wrap with ANSI color escapes when colored."""
    aligned = f"{text:{align}{width}s}"
    # Avoid emitting trailing ANSI reset escapes on uncolored cells (~, ?).
    if color is report.BC_NONE:
        return aligned
    return report.color_format(True, "{}{}{}", color, aligned, report.BC_ENDC)


def _format_row(
    row: _TableRow,
    widths: _ColumnWidths,
    numbers: Mapping[_Footnote, str],
    use_color: bool,
) -> str:
    """Render one formatted table line with aligned columns and footnotes."""
    baseline_text = (
        numbers[row.baseline_cell_footnote]
        if row.baseline_cell_footnote is not None
        else row.baseline_cell
    )
    name_color = report.BC_HEADER if use_color else report.BC_NONE
    delta_color = (
        report.get_color(row.change_ratio) if use_color else report.BC_NONE
    )
    name_col = _align_and_color(row.name, widths.name, name_color, align="<")
    baseline_col = f"{baseline_text:>{widths.value}s}"
    contender_col = f"{row.contender_cell:>{widths.value}s}"
    delta_col = _align_and_color(row.delta_text, widths.delta, delta_color)
    line = f"{name_col}  {baseline_col}  {contender_col}  {delta_col}"
    marks = [numbers[footnote] for footnote in row.trailing_footnotes]
    return " ".join(filter(None, (line, row.sample_info, *marks)))


def _row_footnotes(row: _TableRow) -> list[_Footnote]:
    """Return all footnotes referenced by row in left-to-right display order."""
    footnotes: list[_Footnote] = []
    if row.baseline_cell_footnote is not None:
        footnotes.append(row.baseline_cell_footnote)
    footnotes.extend(row.trailing_footnotes)
    return footnotes


def _render_table(
    spec: _MetricSpec,
    rows: Sequence[_TableRow],
    use_color: bool,
) -> tuple[list[str], dict[_Footnote, str]]:
    """Render one metric table including header, rows, geomean, and notes."""
    name_width = max(len("geomean"), *(len(row.name) for row in rows))
    value_width = max(
        len(spec.title),
        *(max(len(row.baseline_cell), len(row.contender_cell)) for row in rows),
    )
    render_rows = list(rows)
    if len(render_rows) > 1:
        value_pairs = [
            (row.baseline_value, row.contender_value)
            for row in rows
            if row.baseline_value is not None
            and row.contender_value is not None
        ]
        render_rows.append(_format_geomean_row(value_pairs, spec.format_value))
    delta_width = max(
        _MIN_DELTA_WIDTH, *(len(row.delta_text) for row in render_rows)
    )
    widths = _ColumnWidths(
        name=name_width, value=value_width, delta=delta_width
    )
    all_footnotes = [
        footnote for row in render_rows for footnote in _row_footnotes(row)
    ]
    numbers = _number_footnotes(all_footnotes)
    header = (
        f"{'name':<{widths.name}s}"
        f"  {spec.title:>{widths.value}s}"
        f"  {spec.title:>{widths.value}s}"
        f"  vs base"
    )
    lines = [
        header,
        *(_format_row(row, widths, numbers, use_color) for row in render_rows),
        *_format_footnotes(numbers),
    ]
    return lines, numbers


def _get_counter_names(runs: Iterable[_Run]) -> list[str]:
    """Return user counter names across runs, preserving first-seen order."""
    seen: dict[str, None] = {}
    for run in runs:
        for key, value in run.items():
            # Fields such as error_occurred are booleans, not user counters.
            if (
                key not in _NON_COUNTER_FIELDS
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                seen.setdefault(key, None)
    return list(seen)


def _field_extractor(name: str) -> Callable[[_Run], float | None]:
    """Return an extractor reading a numeric JSON field, or None if absent."""

    def extract(run: _Run) -> float | None:
        return run.get(name)

    return extract


def _metric_specs(pairs: Sequence[_PreparedPair]) -> list[_MetricSpec]:
    """Return ordered metric specifications for all tables to consider."""
    baseline_runs = [run for pair in pairs for run in pair.baseline_runs]
    contender_runs = [run for pair in pairs for run in pair.contender_runs]
    counters = report.intersect(
        _get_counter_names(baseline_runs),
        _get_counter_names(contender_runs),
    )
    specs: list[_MetricSpec] = [
        _MetricSpec(
            "cpu/op",
            lambda run: report.get_timedelta_field_as_seconds(run, "cpu_time"),
            format_time_s,
        ),
        _MetricSpec(
            "time/op",
            lambda run: report.get_timedelta_field_as_seconds(run, "real_time"),
            format_time_s,
        ),
    ]
    specs.extend(
        _MetricSpec(name, _field_extractor(name), format_with_suffix)
        for name in counters
    )
    specs.extend(
        _MetricSpec(title, _field_extractor(field), format_with_suffix)
        for title, field in _MEMORY_METRICS
    )
    return specs


def _render_tables(
    pairs: Sequence[_PreparedPair],
    utest: bool,
    utest_alpha: float,
    use_color: bool,
) -> tuple[list[str], str | None]:
    """Render all non-empty per-metric tables and return lost-memory mark."""
    lines: list[str] = []
    memory_number: str | None = None
    for spec in _metric_specs(pairs):
        rows = _collect_rows(pairs, spec, utest, utest_alpha)
        if not rows:
            continue
        if lines:
            lines.append("")
        table_lines, numbers = _render_table(spec, rows, use_color)
        lines.extend(table_lines)
        # Every row with _LOST_MEMORY_FOOTNOTE also carries the median
        # footnote immediately before it and appears before any geomean notes,
        # so its superscript number is identical in every table.
        memory_number = numbers.get(_LOST_MEMORY_FOOTNOTE, memory_number)
    return lines, memory_number


def _format_memory_notice(
    pairs: Sequence[_PreparedPair], number: str
) -> list[str]:
    """Format post-table notice when an aggregate omits memory metrics."""
    lost = {title for pair in pairs for title in pair.lost_memory_metrics}
    if not lost:
        return []
    titles = [title for title, _ in _MEMORY_METRICS if title in lost]
    verb = "is" if len(titles) == 1 else "are"
    return [
        f"{' and '.join(titles)} {verb} not compared for the benchmarks"
        f" marked {number}:",
        "aggregates have no memory metrics.",
    ]


def _format_partly_compared_notice(names: Sequence[str]) -> list[str]:
    """Format notice listing benchmarks with dropped mismatched time units."""
    if not names:
        return []
    return [
        "Some repetitions were left out, because their time unit differs:",
        *(f"  {name}" for name in names),
    ]


def _format_not_compared_notice(
    not_compared: Sequence[tuple[str, str]],
) -> list[str]:
    """Format notice listing shared benchmarks that could not be compared."""
    if not not_compared:
        return []
    return [
        "Not compared:",
        *(f"  {name} ({reason})" for name, reason in not_compared),
    ]


def format_report(
    baseline: Mapping[str, Any],
    contender: Mapping[str, Any],
    utest: bool = True,
    utest_alpha: float = 0.05,
    use_color: bool = True,
) -> list[str]:
    """Format benchmark comparison results as benchstat-style metric tables.

    Args:
        baseline: Parsed Google Benchmark JSON mapping for baseline runs.
        contender: Parsed Google Benchmark JSON mapping for contender runs.
        utest: Whether to run two-sided Mann-Whitney U tests on repetitions.
        utest_alpha: Significance threshold in (0, 1) for U-test p-values.
        use_color: Whether to emit ANSI terminal colors.

    Returns:
        List of formatted output lines without trailing newlines.

    Raises:
        ValueError: If utest_alpha is not strictly in (0, 1).
    """
    # Also rejects NaN because comparisons with NaN are False.
    if not 0.0 < utest_alpha < 1.0:
        raise ValueError("utest_alpha must be strictly between 0 and 1")

    pairing = _pair_benchmarks(baseline, contender)
    lines, memory_number = _render_tables(
        pairing.pairs, utest, utest_alpha, use_color
    )
    if not lines:
        lines.append("No benchmarks to compare.")
    memory_notice = (
        _format_memory_notice(pairing.pairs, memory_number)
        if memory_number is not None
        else []
    )
    notices = [
        memory_notice,
        _format_partly_compared_notice(_list_partly_compared(pairing)),
        _format_not_compared_notice(_list_not_compared(pairing)),
    ]
    for notice in notices:
        if notice:
            lines.extend(["", *notice])
    return lines


def use_utf8_output(stream: TextIO) -> None:
    """Switch stream to UTF-8 encoding if it supports reconfigure().

    The benchstat report uses characters ('±' and superscript footnote marks)
    that some default encodings lack.

    Args:
        stream: Destination text stream.
    """
    # Streams such as io.StringIO have no reconfigure(), and TextIO omits it.
    reconfigure = getattr(stream, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8")


def print_report(
    baseline: Mapping[str, Any],
    contender: Mapping[str, Any],
    utest: bool = True,
    utest_alpha: float = 0.05,
    use_color: bool = True,
    *,
    stream: TextIO | None = None,
) -> None:
    """Format and write a benchstat comparison report to stream as UTF-8.

    Args:
        baseline: Parsed Google Benchmark JSON mapping for baseline runs.
        contender: Parsed Google Benchmark JSON mapping for contender runs.
        utest: Whether to run two-sided Mann-Whitney U tests on repetitions.
        utest_alpha: Significance threshold in (0, 1) for U-test p-values.
        use_color: Whether to emit ANSI terminal colors.
        stream: Destination text stream; defaults to sys.stdout.
    """
    lines = format_report(
        baseline,
        contender,
        utest=utest,
        utest_alpha=utest_alpha,
        use_color=use_color,
    )
    target = stream if stream is not None else sys.stdout
    use_utf8_output(target)
    for line in lines:
        target.write(f"{line}\n")


# Tests and helpers


def _make_run(
    name: str,
    *,
    real_time: float,
    cpu_time: float,
    repetition_index: int = 0,
    time_unit: str = "ns",
    allocs: float | None = None,
    peak_mem: float | None = None,
    counters: Mapping[str, float] | None = None,
    skipped: bool = False,
    error_occurred: bool = False,
) -> _Run:
    """Build a minimal benchmark iteration JSON entry."""
    entry: _Run = {
        "name": name,
        "run_name": name,
        "run_type": "iteration",
        "repetition_index": repetition_index,
        "iterations": 1,
        "real_time": real_time,
        "cpu_time": cpu_time,
        "time_unit": time_unit,
    }
    if counters:
        entry.update(counters)
    if allocs is not None:
        entry["allocs_per_iter"] = allocs
    if peak_mem is not None:
        entry["max_bytes_used"] = peak_mem
    if skipped:
        entry["skipped"] = True
    if error_occurred:
        entry["error_occurred"] = True
    return entry


def _make_aggregate(
    name: str,
    *,
    aggregate_name: str | None,
    real_time: float | None = None,
    cpu_time: float | None = None,
    iterations: int | None = None,
    aggregate_unit: str = "time",
    time_unit: str | None = "ns",
    counters: Mapping[str, float] | None = None,
) -> _Run:
    """Build a minimal aggregate JSON entry (with optional time fields)."""
    full_name = f"{name}_{aggregate_name}" if aggregate_name else name
    entry: _Run = {
        "name": full_name,
        "run_name": name,
        "run_type": "aggregate",
        "aggregate_unit": aggregate_unit,
    }
    if aggregate_name is not None:
        entry["aggregate_name"] = aggregate_name
    if iterations is not None:
        entry["iterations"] = iterations
    if real_time is not None:
        entry["real_time"] = real_time
    if cpu_time is not None:
        entry["cpu_time"] = cpu_time
    if time_unit is not None:
        entry["time_unit"] = time_unit
    if counters:
        entry.update(counters)
    return entry


def _make_median(
    name: str,
    *,
    real_time: float,
    cpu_time: float | None = None,
    iterations: int | None = 5,
    aggregate_unit: str = "time",
    time_unit: str = "ns",
    counters: Mapping[str, float] | None = None,
) -> _Run:
    """Build a median aggregate JSON entry."""
    return _make_aggregate(
        name,
        aggregate_name="median",
        real_time=real_time,
        cpu_time=real_time if cpu_time is None else cpu_time,
        iterations=iterations,
        aggregate_unit=aggregate_unit,
        time_unit=time_unit,
        counters=counters,
    )


def _load_input(filename: str) -> dict[str, Any]:
    """Load a JSON fixture from tools/gbench/Inputs."""
    inputs_dir = os.path.join(
        os.path.dirname(os.path.realpath(__file__)), "Inputs"
    )
    with open(os.path.join(inputs_dir, filename)) as stream:
        loaded: dict[str, Any] = json.load(stream)
        return loaded


class TestBenchstatHelpers(unittest.TestCase):
    """Unit tests for numeric, duration, sample, and delta helpers."""

    def test_format_with_suffix_zero(self):
        self.assertEqual(format_with_suffix(0), "0.000")
        self.assertEqual(format_with_suffix(-0.0), "0.000")

    def test_format_with_suffix_four_significant_digits(self):
        self.assertEqual(format_with_suffix(1.5), "1.500")
        self.assertEqual(format_with_suffix(12), "12.00")
        self.assertEqual(format_with_suffix(999.9), "999.9")
        self.assertEqual(format_with_suffix(9.9996), "10.00")
        self.assertEqual(format_with_suffix(99.996), "100.0")

    def test_format_with_suffix_scales_up(self):
        self.assertEqual(format_with_suffix(999.96), "1.000K")
        self.assertEqual(format_with_suffix(1000), "1.000K")
        self.assertEqual(format_with_suffix(8256525), "8.257M")
        self.assertEqual(format_with_suffix(4868373980), "4.868G")
        self.assertEqual(format_with_suffix(1234567890123), "1.235T")

    def test_format_with_suffix_sub_units(self):
        self.assertEqual(format_with_suffix(0.0004), "400.0u")
        self.assertEqual(format_with_suffix(-0.0004), "-400.0u")
        self.assertEqual(format_with_suffix(9.9996e-4), "1.000m")
        self.assertEqual(format_with_suffix(0.9996), "999.6m")
        self.assertEqual(format_with_suffix(0.99996), "1.000")
        self.assertEqual(format_with_suffix(1e-20), "0.010a")

    def test_format_time_s(self):
        self.assertEqual(format_time_s(0.0), "0.000ns")
        self.assertEqual(format_time_s(-0.0), "0.000ns")
        self.assertEqual(format_time_s(4.25e-8), "42.50ns")
        self.assertEqual(format_time_s(1.5e-4), "150.0us")
        self.assertEqual(format_time_s(0.1147), "114.7ms")
        self.assertEqual(format_time_s(3.071), "3.071s")
        self.assertEqual(format_time_s(9.99996e-7), "1.000us")
        self.assertEqual(format_time_s(0.99996), "1.000s")

    def test_summarize_sample_empty_raises(self):
        with self.assertRaises(ValueError):
            summarize_sample([])

    def test_summarize_sample_single_value_has_no_spread(self):
        self.assertEqual(summarize_sample([5.0]), (5.0, None))

    def test_summarize_sample_fewer_than_six_uses_min_max(self):
        self.assertEqual(summarize_sample([90.0, 110.0]), (100.0, "10%"))

    def test_summarize_sample_six_or_more_uses_binomial_ci(self):
        # For n=9, the 95% binomial CI uses indices 1..7 (100..100 -> 0%),
        # whereas min-max (1..1000) would report 900%.
        values = [1.0, *([100.0] * 7), 1000.0]
        self.assertEqual(summarize_sample(values), (100.0, "0%"))

    def test_summarize_sample_zero_median(self):
        self.assertEqual(summarize_sample([0.0, 0.0, 0.0]), (0.0, "0%"))
        self.assertEqual(summarize_sample([0.0, 0.0, 5.0]), (0.0, "?"))

    def test_summarize_sample_interval_crossing_or_touching_zero(self):
        self.assertEqual(summarize_sample([-1.0, 1.0, 2.0]), (1.0, "?"))
        self.assertEqual(summarize_sample([-12.0, -10.0, 0.0]), (-10.0, "?"))
        self.assertEqual(summarize_sample([-12.0, -10.0, 1.0]), (-10.0, "?"))

    def test_summarize_sample_negative_median(self):
        self.assertEqual(summarize_sample([-15.0, -10.0, -9.0]), (-10.0, "50%"))

    def test_format_delta_pct(self):
        self.assertEqual(_format_delta_pct(-1e-16), ("0.00%", 0.0))
        self.assertEqual(_format_delta_pct(1e-16), ("0.00%", 0.0))
        self.assertEqual(_format_delta_pct(0.1), ("+10.00%", 0.1))
        self.assertEqual(_format_delta_pct(-0.25), ("-25.00%", -0.25))


class TestBenchstatReport(unittest.TestCase):
    """End-to-end and edge-case tests for format_report."""

    MEDIAN_FOOTNOTE = (
        # First line of the median-aggregate footnote with superscript 1.
        "¹ At least one input has only the aggregates of this benchmark: its"
        " median",
        # Indented continuation line of the median-aggregate footnote.
        "  aggregate is used (no ±), and there is no U test.",
    )

    def test_invalid_utest_alpha_raises(self):
        empty: dict[str, Any] = {"benchmarks": []}
        for bad_alpha in (0.0, 1.0, -0.1, float("nan")):
            with self.assertRaises(ValueError):
                format_report(empty, empty, utest_alpha=bad_alpha)

    def test_synthetic_multi_metric_report(self):
        baseline_runs = [
            _make_run(
                "BM_Kernel",
                repetition_index=index,
                real_time=100.0 + index * 0.1,
                cpu_time=200.0 + index * 0.1,
                allocs=1000.0 + index,
                peak_mem=4096.0,
                counters={"CYCLES": 500.0 + index, "OnlyBase": 1.0},
            )
            for index in range(10)
        ]
        contender_runs = [
            _make_run(
                "BM_Kernel",
                repetition_index=index,
                real_time=100.05 + index * 0.1,
                cpu_time=150.0 + index * 0.1,
                allocs=2000.0 + index,
                peak_mem=2048.0,
                counters={"OnlyCont": 1.0, "CYCLES": 250.0 + index},
            )
            for index in range(10)
        ]
        baseline_runs.append(
            _make_run("BM_Tiny", real_time=10.0, cpu_time=10.0)
        )
        contender_runs.append(
            _make_run("BM_Tiny", real_time=20.0, cpu_time=20.0)
        )
        # Non-median aggregates (e.g. mean) must be ignored when reps exist.
        baseline_runs.append(
            _make_aggregate(
                "BM_Kernel",
                aggregate_name="mean",
                real_time=1e9,
                cpu_time=1e9,
            )
        )
        lines = format_report(
            {"benchmarks": baseline_runs},
            {"benchmarks": contender_runs},
            utest=True,
            use_color=False,
        )
        # Exact alignment and values across time, counter, and memory tables.
        expected = textwrap.dedent(
            """\
            name             cpu/op        cpu/op  vs base
            BM_Kernel  200.5ns ± 0%  150.5ns ± 0%   -24.94% (p=0.000 n=10)
            BM_Tiny         10.00ns       20.00ns  +100.00% (n=1)
            geomean         44.77ns       54.85ns   +22.52%

            name            time/op       time/op  vs base
            BM_Kernel  100.5ns ± 0%  100.5ns ± 0%         ~ (p=0.734 n=10)
            BM_Tiny         10.00ns       20.00ns  +100.00% (n=1)
            geomean         31.69ns       44.83ns   +41.46%

            name           CYCLES      CYCLES  vs base
            BM_Kernel  504.5 ± 1%  254.5 ± 1%   -49.55% (p=0.000 n=10)

            name         allocs/op    allocs/op  vs base
            BM_Kernel  1.004K ± 0%  2.005K ± 0%   +99.55% (p=0.000 n=10)

            name       peak-mem(B)  peak-mem(B)  vs base
            BM_Kernel  4.096K ± 0%  2.048K ± 0%   -50.00% (p=0.000 n=10)"""
        ).split("\n")
        self.assertEqual(lines, expected)

    def _split_test6_inputs(self):
        with_repetitions = _load_input("test6_run.json")
        aggregated_names = {
            entry["run_name"]
            for entry in with_repetitions["benchmarks"]
            if entry.get("run_type") == "aggregate"
        }
        aggregates_only = {
            "benchmarks": [
                entry
                for entry in with_repetitions["benchmarks"]
                if entry.get("run_type") == "aggregate"
                or entry["run_name"] not in aggregated_names
            ]
        }
        return with_repetitions, aggregates_only

    def test_test6_run_repetitions_vs_aggregates(self):
        baseline, contender = self._split_test6_inputs()
        lines = format_report(baseline, contender, use_color=False)
        expected = [
            # cpu/op table header aligned to longest name and value width.
            "name                                        cpu/op         cpu/op"
            "  vs base",
            # Explicit repetitions:2 compared against its median aggregate.
            "BM_ExplicitRepetitions/repeats:2      1.250ns ± 0%        1.250ns"
            "     0.00% (n=2) ¹",
            # Implicit 4 repetitions compared against their median aggregate.
            "BM_ImplicitRepetitions                1.254ns ± 2%        1.254ns"
            "     0.00% (n=4) ¹",
            # Skipped first repetition leaves n=2 kept repetitions.
            "BM_SkippedFirstRepetition/repeats:3  1.860us ± 11%        1.860us"
            "     0.00% (n=2) ¹",
            # cpu/op geomean row across all three benchmarks.
            "geomean                                    14.29ns        14.29ns"
            "     0.00%",
            *self.MEDIAN_FOOTNOTE,
            "",
            # time/op table header aligned to longest name and value width.
            "name                                       time/op        time/op"
            "  vs base",
            # time/op row for explicit repetitions.
            "BM_ExplicitRepetitions/repeats:2      1.250ns ± 0%        1.250ns"
            "     0.00% (n=2) ¹",
            # time/op row for implicit repetitions.
            "BM_ImplicitRepetitions                1.254ns ± 2%        1.254ns"
            "     0.00% (n=4) ¹",
            # time/op row for skipped first repetition.
            "BM_SkippedFirstRepetition/repeats:3  2.146us ± 22%        2.146us"
            "     0.00% (n=2) ¹",
            # time/op geomean row across all three benchmarks.
            "geomean                                    14.98ns        14.98ns"
            "     0.00%",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(lines, expected)

    def test_inputs_not_modified(self):
        baseline, contender = self._split_test6_inputs()
        snapshot = copy.deepcopy((baseline, contender))
        format_report(baseline, contender, use_color=False)
        self.assertEqual((baseline, contender), snapshot)

    def test_color_of_changes(self):
        baseline = {
            "benchmarks": [
                _make_median("BM_Agg", real_time=200.0, iterations=3),
                *(
                    _make_run(
                        "BM_Same",
                        repetition_index=index,
                        real_time=100.0,
                        cpu_time=100.0,
                    )
                    for index in range(3)
                ),
                _make_run("BM_Zero", real_time=50.0, cpu_time=0.0),
            ]
        }
        contender = {
            "benchmarks": [
                _make_median("BM_Agg", real_time=100.0, iterations=3),
                *(
                    _make_run(
                        "BM_Same",
                        repetition_index=index,
                        real_time=100.0,
                        cpu_time=100.0,
                    )
                    for index in range(3)
                ),
                _make_run("BM_Zero", real_time=50.0, cpu_time=3.0),
            ]
        }
        lines = format_report(baseline, contender, use_color=True)
        colors = {"h": "\033[92m", "c": "\033[96m", "w": "\033[97m"}
        expected = [
            # cpu/op table header.
            "name           cpu/op        cpu/op  vs base",
            # Improvement better than -7% uses cyan.
            "{h}BM_Agg {e}       200.0ns       100.0ns  {c} -50.00%{e} (n=3) ¹",
            # Non-significant change (~) has no color escapes around '~'.
            "{h}BM_Same{e}  100.0ns ± 0%  100.0ns ± 0%         ~ (p=1.000 n=3)",
            # Undefined change (?) from zero has no color escapes around '?'.
            "{h}BM_Zero{e}       0.000ns       3.000ns         ? (n=1)",
            # Geomean with zero baseline places footnote 2 in baseline cell.
            "{h}geomean{e}             ²       31.07ns         ?",
            *self.MEDIAN_FOOTNOTE,
            # Footnote 2 explains non-positive geomean input.
            "² values must be >0 to compute geomean",
            "",
            # time/op table header.
            "name          time/op       time/op  vs base",
            # Improvement better than -7% uses cyan.
            "{h}BM_Agg {e}       200.0ns       100.0ns  {c} -50.00%{e} (n=3) ¹",
            # Non-significant change (~) has no color escapes around '~'.
            "{h}BM_Same{e}  100.0ns ± 0%  100.0ns ± 0%         ~ (p=1.000 n=3)",
            # Equal non-zero values show white 0.00%.
            "{h}BM_Zero{e}       50.00ns       50.00ns  {w}   0.00%{e} (n=1)",
            # Overall geomean improvement uses cyan.
            "{h}geomean{e}       100.0ns       79.37ns  {c} -20.63%{e}",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            lines, [line.format(e="\033[0m", **colors) for line in expected]
        )

    def test_no_reset_after_uncolored_cell(self):
        baseline = {
            "benchmarks": [
                *(
                    _make_run(
                        "BM_Same",
                        repetition_index=index,
                        real_time=100.0,
                        cpu_time=100.0,
                    )
                    for index in range(3)
                ),
                _make_run("BM_Zero", real_time=0.0, cpu_time=0.0),
            ]
        }
        contender = {
            "benchmarks": [
                *(
                    _make_run(
                        "BM_Same",
                        repetition_index=index,
                        real_time=100.0,
                        cpu_time=100.0,
                    )
                    for index in range(3)
                ),
                _make_run("BM_Zero", real_time=3.0, cpu_time=3.0),
            ]
        }
        lines = format_report(baseline, contender, use_color=True)
        # '~' and '?' cells must not emit dangling ANSI reset escapes.
        self.assertIn(
            "\033[92mBM_Same\033[0m  100.0ns ± 0%  100.0ns ± 0%"
            "         ~ (p=1.000 n=3)",
            lines,
        )
        self.assertIn(
            "\033[92mBM_Zero\033[0m       0.000ns       3.000ns"
            "         ? (n=1)",
            lines,
        )

    def test_regression_above_five_percent_is_red(self):
        baseline = {
            "benchmarks": [
                _make_run("BM_Slow", real_time=100.0, cpu_time=100.0)
            ]
        }
        contender = {
            "benchmarks": [
                _make_run("BM_Slow", real_time=106.0, cpu_time=106.0)
            ]
        }
        lines = format_report(baseline, contender, use_color=True)
        # Exact colorized regression line uses BC_FAIL (\033[91m) on +6.00%.
        self.assertEqual(
            lines[1],
            "\033[92mBM_Slow\033[0m  100.0ns  106.0ns  "
            "\033[91m  +6.00%\033[0m (n=1)",
        )

    def test_not_compared_time_units_differ(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_Units", real_time=10.0, cpu_time=10.0, time_unit="ns"
                )
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_Units", real_time=10.0, cpu_time=10.0, time_unit="us"
                )
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        self.assertIn("  BM_Units (time units differ)", lines)

    def test_not_compared_skipped_or_failed(self):
        baseline = {
            "benchmarks": [
                _make_run("BM_Skip", real_time=0.0, cpu_time=0.0, skipped=True),
                _make_run(
                    "BM_SameFail", real_time=0.0, cpu_time=0.0, skipped=True
                ),
            ]
        }
        contender = {
            "benchmarks": [
                _make_run("BM_Skip", real_time=10.0, cpu_time=10.0),
                _make_run(
                    "BM_SameFail",
                    real_time=0.0,
                    cpu_time=0.0,
                    error_occurred=True,
                ),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        self.assertIn("  BM_Skip (skipped or failed)", lines)
        self.assertIn("  BM_SameFail (skipped or failed)", lines)

    def test_not_compared_no_median_aggregate(self):
        baseline = {
            "benchmarks": [
                _make_median("BM_NoIter", real_time=10.0, iterations=None),
                _make_aggregate(
                    "BM_NoName_median",
                    aggregate_name=None,
                    real_time=10.0,
                    cpu_time=10.0,
                    iterations=5,
                ),
            ]
        }
        contender = {
            "benchmarks": [
                _make_median("BM_NoIter", real_time=12.0, iterations=5),
                _make_aggregate(
                    "BM_NoName_median",
                    aggregate_name=None,
                    real_time=12.0,
                    cpu_time=12.0,
                    iterations=5,
                ),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        self.assertIn("  BM_NoIter (no median aggregate)", lines)
        self.assertIn("  BM_NoName_median (no median aggregate)", lines)

    def test_not_compared_two_reasons(self):
        baseline = {
            "benchmarks": [
                _make_median("BM_DiffFail", real_time=10.0, iterations=None)
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_DiffFail",
                    real_time=0.0,
                    cpu_time=0.0,
                    error_occurred=True,
                )
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        self.assertIn(
            "  BM_DiffFail (baseline: no median aggregate;"
            " contender: skipped or failed)",
            lines,
        )

    def test_percentage_median_aggregate_is_not_stand_in(self):
        baseline = {
            "benchmarks": [
                _make_median(
                    "BM_Pct",
                    real_time=0.5,
                    iterations=5,
                    aggregate_unit="percentage",
                )
            ]
        }
        contender = {
            "benchmarks": [
                _make_median(
                    "BM_Pct",
                    real_time=0.6,
                    iterations=5,
                    aggregate_unit="percentage",
                )
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        self.assertIn("  BM_Pct (no median aggregate)", lines)

    def test_first_median_aggregate_used(self):
        baseline = {
            "benchmarks": [
                _make_median("BM_Multi", real_time=100.0, iterations=3),
                _make_median("BM_Multi", real_time=999.0, iterations=3),
            ]
        }
        contender = {
            "benchmarks": [
                _make_median("BM_Multi", real_time=200.0, iterations=3),
                _make_median("BM_Multi", real_time=888.0, iterations=3),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        self.assertIn("BM_Multi  100.0ns  200.0ns  +100.00% (n=3) ¹", lines)

    def test_delta_column_widens_for_long_change(self):
        baseline = {
            "benchmarks": [
                _make_run("BM_Big", real_time=10.0, cpu_time=10.0),
                _make_run("BM_Small", real_time=100.0, cpu_time=100.0),
            ]
        }
        contender = {
            "benchmarks": [
                _make_run("BM_Big", real_time=110.0, cpu_time=110.0),
                _make_run("BM_Small", real_time=110.0, cpu_time=110.0),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        expected_cpu = [
            # Header uses BM_Small's width (8) while delta column widens to 9.
            "name       cpu/op   cpu/op  vs base",
            # +1000.00% widens the delta column from 8 to 9 characters.
            "BM_Big    10.00ns  110.0ns  +1000.00% (n=1)",
            # Shorter delta pads to width 9 so '(n=1)' aligns vertically.
            "BM_Small  100.0ns  110.0ns    +10.00% (n=1)",
            # Geomean delta also pads to width 9.
            "geomean   31.62ns  110.0ns   +247.85%",
        ]
        self.assertEqual(lines[:4], expected_cpu)

    def test_rows_keep_baseline_order(self):
        baseline = {
            "benchmarks": [
                _make_run("BM_B", real_time=10.0, cpu_time=10.0),
                _make_run("BM_A", real_time=20.0, cpu_time=20.0),
            ]
        }
        contender = {
            "benchmarks": [
                _make_run("BM_A", real_time=22.0, cpu_time=22.0),
                _make_run("BM_B", real_time=11.0, cpu_time=11.0),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        row_names = [line.split()[0] for line in lines[1:3]]
        self.assertEqual(row_names, ["BM_B", "BM_A"])

    def test_entries_without_times_ignored(self):
        baseline = {
            "benchmarks": [
                _make_aggregate("BM_Comp", aggregate_name="BigO"),
                _make_aggregate("BM_Comp", aggregate_name="RMS"),
            ]
        }
        contender = {
            "benchmarks": [
                _make_aggregate("BM_Comp", aggregate_name="BigO"),
                _make_aggregate("BM_Comp", aggregate_name="RMS"),
            ]
        }
        self.assertEqual(
            format_report(baseline, contender, use_color=False),
            ["No benchmarks to compare."],
        )

    def test_partly_compared_notice_names_benchmarks(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_Mixed",
                    repetition_index=0,
                    real_time=100.0,
                    cpu_time=100.0,
                    time_unit="ns",
                ),
                _make_run(
                    "BM_Mixed",
                    repetition_index=1,
                    real_time=2.0,
                    cpu_time=2.0,
                    time_unit="us",
                ),
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_Mixed",
                    repetition_index=0,
                    real_time=110.0,
                    cpu_time=110.0,
                    time_unit="ns",
                )
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        header = (
            "Some repetitions were left out, because their time unit differs:"
        )
        index = lines.index(header)
        self.assertEqual(lines[index + 1], "  BM_Mixed")

    def test_empty_comparison(self):
        baseline = {
            "benchmarks": [_make_run("BM_A", real_time=10.0, cpu_time=10.0)]
        }
        contender = {
            "benchmarks": [_make_run("BM_B", real_time=10.0, cpu_time=10.0)]
        }
        self.assertEqual(
            format_report(baseline, contender, use_color=False),
            ["No benchmarks to compare."],
        )

    def test_memory_notice(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_Lost",
                    repetition_index=index,
                    real_time=200.0 + index,
                    cpu_time=200.0 + index,
                    allocs=0.0,
                )
                for index in range(2)
            ]
        }
        contender = {
            "benchmarks": [
                _make_median("BM_Lost", real_time=150.0, iterations=2)
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        # Singular verb when only one memory metric (allocs/op) is lost.
        self.assertIn(
            "allocs/op is not compared for the benchmarks marked ²:", lines
        )
        self.assertIn("aggregates have no memory metrics.", lines)

    def test_memory_notice_plural_with_both_metrics_lost(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_Lost",
                    repetition_index=index,
                    real_time=200.0 + index,
                    cpu_time=200.0 + index,
                    allocs=10.0,
                    peak_mem=4096.0,
                )
                for index in range(2)
            ]
        }
        contender = {
            "benchmarks": [
                _make_median("BM_Lost", real_time=150.0, iterations=2)
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        # Plural verb when both allocs/op and peak-mem(B) are lost.
        self.assertIn(
            "allocs/op and peak-mem(B) are not compared for the benchmarks"
            " marked ²:",
            lines,
        )

    def test_memory_metrics_lost_when_baseline_is_aggregate(self):
        baseline = {
            "benchmarks": [
                _make_median("BM_Lost", real_time=150.0, iterations=2)
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_Lost",
                    repetition_index=index,
                    real_time=200.0 + index,
                    cpu_time=200.0 + index,
                    allocs=10.0,
                )
                for index in range(2)
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        # Row carries both median (¹) and lost-memory (²) marks.
        self.assertIn(
            "BM_Lost       150.0ns  200.5ns ± 0%   +33.67% (n=2) ¹ ²", lines
        )
        self.assertIn(
            "allocs/op is not compared for the benchmarks marked ²:", lines
        )

    def test_footnote_numbering(self):
        baseline = {
            "benchmarks": [
                *(
                    _make_run(
                        "BM_Lost",
                        repetition_index=index,
                        real_time=200.0 + index,
                        cpu_time=200.0 + index,
                        allocs=0.0,
                    )
                    for index in range(2)
                ),
                _make_run("BM_ToZero", real_time=3.0, cpu_time=3.0),
                _make_run("BM_Zero", real_time=0.0, cpu_time=0.0),
            ]
        }
        contender = {
            "benchmarks": [
                _make_median("BM_Lost", real_time=150.0, iterations=2),
                _make_run("BM_ToZero", real_time=0.0, cpu_time=0.0),
                _make_run("BM_Zero", real_time=0.0, cpu_time=0.0),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        # BM_Lost carries superscripts 1 (median) and 2 (lost memory).
        self.assertIn(
            "BM_Lost    200.5ns ± 0%       150.0ns   -25.19% (n=2) ¹ ²", lines
        )
        # Geomean numbers baseline footnote (3) before ratio footnote (4).
        self.assertIn(
            "geomean               ³                       ? ³ ⁴", lines
        )

    def test_geomean_with_zero_values(self):
        baseline = {
            "benchmarks": [
                _make_run("BM_Zero", real_time=0.0, cpu_time=0.0),
                _make_run("BM_Pos", real_time=2.0, cpu_time=2.0),
            ]
        }
        contender = {
            "benchmarks": [
                _make_run("BM_Zero", real_time=0.0, cpu_time=0.0),
                _make_run("BM_Pos", real_time=8.0, cpu_time=8.0),
            ]
        }
        lines = format_report(baseline, contender, use_color=False)
        # Both geomean cells are missing (¹); 0/0 counts as ratio 1.0 -> +100%.
        self.assertIn("geomean        ¹           +100.00% ¹", lines)

    def test_non_finite_values_read_as_zero(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_Bad", real_time=float("nan"), cpu_time=float("inf")
                )
            ]
        }
        contender = {
            "benchmarks": [_make_run("BM_Bad", real_time=0.0, cpu_time=0.0)]
        }
        lines = format_report(baseline, contender, use_color=False)
        # NaN and +inf normalize to 0.000ns, matching contender's 0.000ns.
        self.assertIn("BM_Bad   0.000ns  0.000ns     0.00% (n=1)", lines)

    def test_p_value_below_alpha_is_significant(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_X",
                    repetition_index=index,
                    real_time=100.0 + index,
                    cpu_time=100.0 + index,
                )
                for index in range(2)
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_X",
                    repetition_index=index,
                    real_time=110.0 + index,
                    cpu_time=110.0 + index,
                )
                for index in range(2)
            ]
        }
        with unittest.mock.patch.object(stats, "mannwhitneyu") as utest_mock:
            utest_mock.return_value.pvalue = math.nextafter(0.05, 0.0)
            lines = format_report(
                baseline, contender, utest_alpha=0.05, use_color=False
            )
            self.assertIn("+9.95% (p=0.050 n=2)", "\n".join(lines))

    def test_p_value_equal_to_alpha_is_not_significant(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_X",
                    repetition_index=index,
                    real_time=100.0 + index,
                    cpu_time=100.0 + index,
                )
                for index in range(2)
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_X",
                    repetition_index=index,
                    real_time=110.0 + index,
                    cpu_time=110.0 + index,
                )
                for index in range(2)
            ]
        }
        with unittest.mock.patch.object(stats, "mannwhitneyu") as utest_mock:
            utest_mock.return_value.pvalue = 0.05
            lines = format_report(
                baseline, contender, utest_alpha=0.05, use_color=False
            )
            self.assertIn("~ (p=0.050 n=2)", "\n".join(lines))

    def test_nan_p_value_reads_as_one(self):
        baseline = {
            "benchmarks": [
                _make_run(
                    "BM_X",
                    repetition_index=index,
                    real_time=100.0 + index,
                    cpu_time=100.0 + index,
                )
                for index in range(2)
            ]
        }
        contender = {
            "benchmarks": [
                _make_run(
                    "BM_X",
                    repetition_index=index,
                    real_time=110.0 + index,
                    cpu_time=110.0 + index,
                )
                for index in range(2)
            ]
        }
        with unittest.mock.patch.object(stats, "mannwhitneyu") as utest_mock:
            utest_mock.return_value.pvalue = float("nan")
            lines = format_report(
                baseline, contender, utest_alpha=0.05, use_color=False
            )
            self.assertIn("~ (p=1.000 n=2)", "\n".join(lines))


class TestBenchstatPrint(unittest.TestCase):
    """Tests for UTF-8 stream handling and print_report."""

    def test_use_utf8_output(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251", newline="\n")
        self.addCleanup(stream.close)
        use_utf8_output(stream)
        # cp1251 cannot encode '¹'; reconfigure() must switch to UTF-8.
        stream.write("±¹")
        stream.flush()
        self.assertEqual(raw.getvalue(), b"\xc2\xb1\xc2\xb9")

        string_stream = io.StringIO()
        use_utf8_output(string_stream)
        string_stream.write("±¹")
        self.assertEqual(string_stream.getvalue(), "±¹")

    def test_print_report_writes_utf8_to_stream(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251", newline="\n")
        self.addCleanup(stream.close)
        baseline = {
            "benchmarks": [_make_run("BM_X", real_time=100.0, cpu_time=100.0)]
        }
        contender = {
            "benchmarks": [_make_median("BM_X", real_time=110.0, iterations=2)]
        }
        print_report(baseline, contender, use_color=False, stream=stream)
        stream.flush()
        output = raw.getvalue().decode("utf-8").splitlines()
        # Stream switches to UTF-8 and renders the median-aggregate row.
        self.assertIn("BM_X     100.0ns  110.0ns   +10.00% (n=1+2) ¹", output)


if __name__ == "__main__":
    unittest.main()

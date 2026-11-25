# type: ignore

"""
report.py - Utilities for reporting statistics about benchmark results
"""

import copy
import math
import os
import random
import re
import unittest
import unittest.mock

from numpy import array, median
from scipy.stats import binom, gmean, mannwhitneyu


class BenchmarkColor:
    def __init__(self, name, code):
        self.name = name
        self.code = code

    def __repr__(self):
        return "%s%r" % (self.__class__.__name__, (self.name, self.code))

    def __format__(self, format):
        return self.code


# Benchmark Colors Enumeration
BC_NONE = BenchmarkColor("NONE", "")
BC_MAGENTA = BenchmarkColor("MAGENTA", "\033[95m")
BC_CYAN = BenchmarkColor("CYAN", "\033[96m")
BC_OKBLUE = BenchmarkColor("OKBLUE", "\033[94m")
BC_OKGREEN = BenchmarkColor("OKGREEN", "\033[32m")
BC_HEADER = BenchmarkColor("HEADER", "\033[92m")
BC_WARNING = BenchmarkColor("WARNING", "\033[93m")
BC_WHITE = BenchmarkColor("WHITE", "\033[97m")
BC_FAIL = BenchmarkColor("FAIL", "\033[91m")
BC_ENDC = BenchmarkColor("ENDC", "\033[0m")
BC_BOLD = BenchmarkColor("BOLD", "\033[1m")
BC_UNDERLINE = BenchmarkColor("UNDERLINE", "\033[4m")

UTEST_MIN_REPETITIONS = 2
UTEST_OPTIMAL_REPETITIONS = 9  # Lowest reasonable number, More is better.
UTEST_COL_NAME = "_pvalue"

_TIME_UNIT_TO_SECONDS_MULTIPLIER = {
    "s": 1.0,
    "ms": 1e-3,
    "us": 1e-6,
    "ns": 1e-9,
}


def color_format(use_color, fmt_str, *args, **kwargs):
    """
    Return the result of 'fmt_str.format(*args, **kwargs)' after transforming
    'args' and 'kwargs' according to the value of 'use_color'. If 'use_color'
    is False then all color codes in 'args' and 'kwargs' are replaced with
    the empty string.
    """
    assert use_color is True or use_color is False
    if not use_color:
        args = [
            arg if not isinstance(arg, BenchmarkColor) else BC_NONE
            for arg in args
        ]
        kwargs = {
            key: arg if not isinstance(arg, BenchmarkColor) else BC_NONE
            for key, arg in kwargs.items()
        }
    return fmt_str.format(*args, **kwargs)


def get_color(res):
    """
    Return the color for the relative change 'res'; None means that there is
    no change to report.
    """
    if res is None:
        return BC_NONE
    if res > 0.05:
        return BC_FAIL
    elif res > -0.07:
        return BC_WHITE
    else:
        return BC_CYAN


def find_longest_name(benchmark_list):
    """
    Return the length of the longest benchmark name in a given list of
    benchmark JSON objects
    """
    longest_name = 1
    for bc in benchmark_list:
        if len(bc["name"]) > longest_name:
            longest_name = len(bc["name"])
    return longest_name


def calculate_change(old_val, new_val):
    """
    Return a float representing the decimal change between old_val and new_val.
    """
    if old_val == 0 and new_val == 0:
        return 0.0
    if old_val == 0:
        return float(new_val - old_val) / (float(old_val + new_val) / 2)
    return float(new_val - old_val) / abs(old_val)


def filter_benchmark(json_orig, family, replacement=""):
    """
    Apply a filter to the json, and only leave the 'family' of benchmarks.
    """
    regex = re.compile(family)
    filtered = {}
    filtered["benchmarks"] = []
    for be in json_orig["benchmarks"]:
        if not regex.search(be["name"]):
            continue
        filteredbench = copy.deepcopy(be)  # Do NOT modify the old name!
        filteredbench["name"] = regex.sub(replacement, filteredbench["name"])
        filtered["benchmarks"].append(filteredbench)
    return filtered


def get_unique_benchmark_names(json):
    """
    While *keeping* the order, give all the unique 'names' used for benchmarks.
    """
    seen = set()
    uniqued = [
        x["name"]
        for x in json["benchmarks"]
        if x["name"] not in seen and (seen.add(x["name"]) or True)
    ]
    return uniqued


def intersect(list1, list2):
    """
    Given two lists, get a new list consisting of the elements only contained
    in *both of the input lists*, while preserving the ordering.
    """
    return [x for x in list1 if x in list2]


def is_potentially_comparable_benchmark(x):
    return "time_unit" in x and "real_time" in x and "cpu_time" in x


def partition_benchmarks(json1, json2):
    """
    While preserving the ordering, find benchmarks with the same names in
    both of the inputs, and group them.
    (i.e. partition/filter into groups with common name)
    """
    json1_unique_names = get_unique_benchmark_names(json1)
    json2_unique_names = get_unique_benchmark_names(json2)
    names = intersect(json1_unique_names, json2_unique_names)
    partitions = []
    for name in names:
        time_unit = None
        # Pick the time unit from the first entry of the lhs benchmark.
        # We should be careful not to crash with unexpected input.
        for x in json1["benchmarks"]:
            if x["name"] == name and is_potentially_comparable_benchmark(x):
                time_unit = x["time_unit"]
                break
        if time_unit is None:
            continue
        # Filter by name and time unit.
        # All the repetitions are assumed to be comparable.
        lhs = [
            x
            for x in json1["benchmarks"]
            if x["name"] == name
            and x["time_unit"] == time_unit
            and not x.get("skipped", False)
            and not x.get("error_occurred", False)
        ]
        rhs = [
            x
            for x in json2["benchmarks"]
            if x["name"] == name
            and x["time_unit"] == time_unit
            and not x.get("skipped", False)
            and not x.get("error_occurred", False)
        ]

        if len(lhs) == 0 or len(rhs) == 0:
            continue

        partitions.append([lhs, rhs])
    return partitions


def get_timedelta_field_as_seconds(benchmark, field_name):
    """
    Get value of field_name field of benchmark, which is time with time unit
    time_unit, as time in seconds.
    """
    timedelta = benchmark[field_name]
    time_unit = benchmark.get("time_unit", "s")
    return timedelta * _TIME_UNIT_TO_SECONDS_MULTIPLIER.get(time_unit)


def calculate_geomean(json):
    """
    Extract all real/cpu times from all the benchmarks as seconds,
    and calculate their geomean.
    """
    times = []
    for benchmark in json["benchmarks"]:
        if "run_type" in benchmark and benchmark["run_type"] == "aggregate":
            continue
        if benchmark.get("skipped", False) or benchmark.get(
            "error_occurred", False
        ):
            continue
        times.append(
            [
                get_timedelta_field_as_seconds(benchmark, "real_time"),
                get_timedelta_field_as_seconds(benchmark, "cpu_time"),
            ]
        )
    return gmean(times) if times else array([])


def extract_field(partition, field_name):
    # The count of elements may be different. We want *all* of them.
    lhs = [x[field_name] for x in partition[0]]
    rhs = [x[field_name] for x in partition[1]]
    return [lhs, rhs]


def calc_utest(timings_cpu, timings_time):
    min_rep_cnt = min(
        len(timings_time[0]),
        len(timings_time[1]),
        len(timings_cpu[0]),
        len(timings_cpu[1]),
    )

    # Does *everything* has at least UTEST_MIN_REPETITIONS repetitions?
    if min_rep_cnt < UTEST_MIN_REPETITIONS:
        return False, None, None

    time_pvalue = mannwhitneyu(
        timings_time[0], timings_time[1], alternative="two-sided"
    ).pvalue
    cpu_pvalue = mannwhitneyu(
        timings_cpu[0], timings_cpu[1], alternative="two-sided"
    ).pvalue

    return (min_rep_cnt >= UTEST_OPTIMAL_REPETITIONS), cpu_pvalue, time_pvalue


def print_utest(bc_name, utest, utest_alpha, first_col_width, use_color=True):
    def get_utest_color(pval):
        return BC_FAIL if pval >= utest_alpha else BC_OKGREEN

    # Check if we failed miserably with minimum required repetitions for utest
    if (
        not utest["have_optimal_repetitions"]
        and utest["cpu_pvalue"] is None
        and utest["time_pvalue"] is None
    ):
        return []

    dsc = "U Test, Repetitions: {} vs {}".format(
        utest["nr_of_repetitions"], utest["nr_of_repetitions_other"]
    )
    dsc_color = BC_OKGREEN

    # We still got some results to show but issue a warning about it.
    if not utest["have_optimal_repetitions"]:
        dsc_color = BC_WARNING
        dsc += (
            f". WARNING: Results unreliable! {UTEST_OPTIMAL_REPETITIONS}+"
            " repetitions recommended."
        )

    special_str = "{}{:<{}s}{endc}{}{:16.4f}{endc}{}{:16.4f}{endc}{}      {}"

    return [
        color_format(
            use_color,
            special_str,
            BC_HEADER,
            f"{bc_name}{UTEST_COL_NAME}",
            first_col_width,
            get_utest_color(utest["time_pvalue"]),
            utest["time_pvalue"],
            get_utest_color(utest["cpu_pvalue"]),
            utest["cpu_pvalue"],
            dsc_color,
            dsc,
            endc=BC_ENDC,
        )
    ]


def get_difference_report(json1, json2, utest=False):
    """
    Calculate and report the difference between each test of two benchmarks
    runs specified as 'json1' and 'json2'. Output is another json containing
    relevant details for each test run.
    """
    assert utest is True or utest is False

    diff_report = []
    partitions = partition_benchmarks(json1, json2)
    for partition in partitions:
        benchmark_name = partition[0][0]["name"]
        label = partition[0][0].get("label", "")
        time_unit = partition[0][0]["time_unit"]
        measurements = []
        utest_results = {}
        # Careful, we may have different repetition count.
        for i in range(min(len(partition[0]), len(partition[1]))):
            bn = partition[0][i]
            other_bench = partition[1][i]
            measurements.append(
                {
                    "real_time": bn["real_time"],
                    "cpu_time": bn["cpu_time"],
                    "real_time_other": other_bench["real_time"],
                    "cpu_time_other": other_bench["cpu_time"],
                    "time": calculate_change(
                        bn["real_time"], other_bench["real_time"]
                    ),
                    "cpu": calculate_change(
                        bn["cpu_time"], other_bench["cpu_time"]
                    ),
                }
            )

        # After processing the whole partition, if requested, do the U test.
        if utest:
            timings_cpu = extract_field(partition, "cpu_time")
            timings_time = extract_field(partition, "real_time")
            have_optimal_repetitions, cpu_pvalue, time_pvalue = calc_utest(
                timings_cpu, timings_time
            )
            if cpu_pvalue is not None and time_pvalue is not None:
                utest_results = {
                    "have_optimal_repetitions": have_optimal_repetitions,
                    "cpu_pvalue": cpu_pvalue,
                    "time_pvalue": time_pvalue,
                    "nr_of_repetitions": len(timings_cpu[0]),
                    "nr_of_repetitions_other": len(timings_cpu[1]),
                }

        # Store only if we had any measurements for given benchmark.
        # E.g. partition_benchmarks will filter out the benchmarks having
        # time units which are not compatible with other time units in the
        # benchmark suite.
        if measurements:
            run_type = partition[0][0].get("run_type", "")
            aggregate_name = (
                partition[0][0]["aggregate_name"]
                if run_type == "aggregate"
                and "aggregate_name" in partition[0][0]
                else ""
            )
            diff_report.append(
                {
                    "name": benchmark_name,
                    "label": label,
                    "measurements": measurements,
                    "time_unit": time_unit,
                    "run_type": run_type,
                    "aggregate_name": aggregate_name,
                    "utest": utest_results,
                }
            )

    lhs_gmean = calculate_geomean(json1)
    rhs_gmean = calculate_geomean(json2)
    if lhs_gmean.any() and rhs_gmean.any():
        diff_report.append(
            {
                "name": "OVERALL_GEOMEAN",
                "label": "",
                "measurements": [
                    {
                        "real_time": lhs_gmean[0],
                        "cpu_time": lhs_gmean[1],
                        "real_time_other": rhs_gmean[0],
                        "cpu_time_other": rhs_gmean[1],
                        "time": calculate_change(lhs_gmean[0], rhs_gmean[0]),
                        "cpu": calculate_change(lhs_gmean[1], rhs_gmean[1]),
                    }
                ],
                "time_unit": "s",
                "run_type": "aggregate",
                "aggregate_name": "geomean",
                "utest": {},
            }
        )

    return diff_report


def print_difference_report(
    json_diff_report,
    include_aggregates_only=False,
    utest=False,
    utest_alpha=0.05,
    use_color=True,
):
    """
    Calculate and report the difference between each test of two benchmarks
    runs specified as 'json1' and 'json2'.
    """
    assert utest is True or utest is False

    first_col_width = find_longest_name(json_diff_report)
    first_col_width = max(first_col_width, len("Benchmark"))
    first_col_width += len(UTEST_COL_NAME)
    fmt_str = (
        "{:<{}s}Time             CPU      Time Old      Time New       CPU Old"
        "       CPU New"
    )
    first_line = fmt_str.format("Benchmark", 12 + first_col_width)
    output_strs = [first_line, "-" * len(first_line)]

    fmt_str = (
        "{}{:<{}s}{endc}{}{:+16.4f}{endc}{}{:+16.4f}{endc}{:14.0f}{:14.0f}"
        "{endc}{:14.0f}{:14.0f}"
    )
    for benchmark in json_diff_report:
        # *If* we were asked to only include aggregates,
        # and if it is non-aggregate, then don't print it.
        if (
            not include_aggregates_only
            or "run_type" not in benchmark
            or benchmark["run_type"] == "aggregate"
        ):
            for measurement in benchmark["measurements"]:
                output_strs += [
                    color_format(
                        use_color,
                        fmt_str,
                        BC_HEADER,
                        benchmark["name"],
                        first_col_width,
                        get_color(measurement["time"]),
                        measurement["time"],
                        get_color(measurement["cpu"]),
                        measurement["cpu"],
                        measurement["real_time"],
                        measurement["real_time_other"],
                        measurement["cpu_time"],
                        measurement["cpu_time_other"],
                        endc=BC_ENDC,
                    )
                ]

        # After processing the measurements, if requested and
        # if applicable (e.g. u-test exists for given benchmark),
        # print the U test.
        if utest and benchmark["utest"]:
            output_strs += print_utest(
                benchmark["name"],
                benchmark["utest"],
                utest_alpha=utest_alpha,
                first_col_width=first_col_width,
                use_color=use_color,
            )

    return output_strs


def _decimal_digits(abs_v):
    """
    Give the number of decimal digits that print a value in [1, 1000) with
    four significant figures (1.000, 10.00, 100.0), like benchstat.
    """
    if round(abs_v, 3) < 10:
        return 3
    if round(abs_v, 2) < 100:
        return 2
    return 1


def format_with_suffix(val):
    """
    Format a numeric value with one to three decimal digits (four significant
    figures) and a decimal SI suffix (K, M, G, etc.).
    Returns 'N/A' if val is None.
    """
    if val is None:
        return "N/A"
    suffixes = ("", "K", "M", "G", "T", "P", "E")
    v = float(val)
    abs_v = abs(v)
    idx = 0
    while (
        round(abs_v, _decimal_digits(abs_v)) >= 1000.0
        and idx < len(suffixes) - 1
    ):
        abs_v /= 1000.0
        v /= 1000.0
        idx += 1
    return f"{v:.{_decimal_digits(abs_v)}f}{suffixes[idx]}"


def format_time_s(seconds):
    """
    Format a duration in seconds using SI time units (s, ms, us, ns).
    """
    if seconds is None:
        return "N/A"
    for unit, per_second in (("ns", 1e9), ("us", 1e6), ("ms", 1e3), ("s", 1)):
        v = seconds * per_second
        digits = _decimal_digits(abs(v))
        if round(abs(v), digits) < 1000 or unit == "s":
            return f"{v:.{digits}f}{unit}"


def summarize_sample(values, confidence=0.95):
    """
    Return (median_value, pct_range_str) using a non-parametric binomial
    quantile confidence interval around the sample median (like benchstat).
    """
    vals = sorted(float(v) for v in values)
    n = len(vals)
    med = float(median(vals))
    if n < 2:
        return med, None
    tail = (1.0 - confidence) / 2.0
    lo_i = int(binom.ppf(tail, n, 0.5)) - 1
    hi_i = int(binom.isf(tail, n, 0.5))
    lo, hi = (
        (vals[0], vals[-1])
        if (lo_i < 0 or hi_i >= n)
        else (vals[lo_i], vals[hi_i])
    )
    if med == 0:
        return med, ("0%" if lo == hi == 0 else "?")
    if (med > 0) != (lo > 0) or (med > 0) != (hi > 0):
        return med, "?"
    pct = max(hi / med - 1.0, 1.0 - lo / med)
    return med, f"{100.0 * pct:.0f}%"


def _is_skipped_or_failed(entry):
    return entry.get("skipped", False) or entry.get("error_occurred", False)


def _is_recognised_aggregate(entry):
    """
    Tell whether the entry is an aggregate that says which one it is: its
    name ends with its 'aggregate_name', like 'BM_X_median'.
    """
    aggregate_name = entry.get("aggregate_name")
    return (
        entry.get("run_type") == "aggregate"
        and aggregate_name is not None
        and entry["name"].endswith(f"_{aggregate_name}")
    )


def _benchstat_benchmark_name(entry):
    """
    Give the name of the benchmark that an entry of an input belongs to, or
    None for an entry that is ignored: it has no times to compare, like the
    BigO and the RMS of a complexity. An aggregate that does not say which
    one it is counts as a benchmark of its own.
    """
    if not is_potentially_comparable_benchmark(entry):
        return None
    if _is_recognised_aggregate(entry):
        return entry["name"].removesuffix(f"_{entry['aggregate_name']}")
    return entry["name"]


def _is_usable_median_aggregate(entry):
    """
    Tell whether the entry can stand in for the repetitions of its benchmark:
    it is the median of their times, and its 'iterations' is their number.
    """
    iterations = entry.get("iterations")
    return (
        _is_recognised_aggregate(entry)
        and entry["aggregate_name"] == "median"
        and entry.get("aggregate_unit") != "percentage"
        and not _is_skipped_or_failed(entry)
        # The library writes a whole number. Note that True is an int, too.
        and isinstance(iterations, int)
        and not isinstance(iterations, bool)
        and iterations >= 1
    )


def _choose_benchstat_runs(name, entries):
    """
    Give the best data that an input has for a benchmark, or else the reason
    why the benchmark cannot be compared. The best data are the repetitions
    that were not skipped and did not fail. Without them, the first usable
    median aggregate stands in for them: a copy of it, renamed to the
    benchmark.
    """
    repetitions = [e for e in entries if e.get("run_type") != "aggregate"]
    kept = [e for e in repetitions if not _is_skipped_or_failed(e)]
    if kept:
        return kept, None
    for entry in entries:
        if _is_usable_median_aggregate(entry):
            # No field is added to the stand-in: an unknown numeric field
            # would be taken for a user counter.
            return [dict(entry, name=name)], None
    if repetitions:
        return [], "skipped or failed"
    return [], "no median aggregate"


def _prepare_benchstat_input(json):
    """
    Give the entries of an input to compare, and the state of every benchmark
    of the input: the number of the entries that are kept for it, and the
    reason why there is none. The benchmarks are in the order of their first
    entry. The input is not modified.
    """
    entries = {}
    for entry in json["benchmarks"]:
        name = _benchstat_benchmark_name(entry)
        if name is not None:
            entries.setdefault(name, []).append(entry)
    prepared = []
    states = {}
    for name, benchmark_entries in entries.items():
        kept, reason = _choose_benchstat_runs(name, benchmark_entries)
        prepared += kept
        states[name] = (len(kept), reason)
    return {"benchmarks": prepared}, states


def _list_not_compared(states1, states2, partitions):
    """
    Give the benchmarks that both inputs have, and that are not among the
    pairs, each one with the reason, in the order of the baseline. If neither
    input has a reason, partition_benchmarks() found no entries with the same
    time unit.
    """
    compared = {lhs[0]["name"] for lhs, _ in partitions}
    return [
        (name, reason or states2[name][1] or "time units differ")
        for name, (_, reason) in states1.items()
        if name in states2 and name not in compared
    ]


def _list_partly_compared(states1, states2, partitions):
    """
    Give the benchmarks that are compared without some of their repetitions,
    in the order of the baseline: partition_benchmarks() only keeps the
    entries whose time unit is that of the first entry of the baseline.
    """
    return [
        lhs[0]["name"]
        for lhs, rhs in partitions
        if len(lhs) < states1[lhs[0]["name"]][0]
        or len(rhs) < states2[rhs[0]["name"]][0]
    ]


def _is_stand_in(run):
    """
    Tell whether the run is a median aggregate that stands in for the
    repetitions of its benchmark: a prepared input has no other aggregate.
    """
    return run.get("run_type") == "aggregate"


def _has_stand_in(lhs, rhs):
    return _is_stand_in(lhs[0]) or _is_stand_in(rhs[0])


def _finite_or_zero(value):
    """
    Give the value, or zero if it is NaN or infinite: such a value should not
    be in the results, and nothing can be calculated from it.
    """
    return value if math.isfinite(value) else 0.0


def _extract_metric_values(runs, extractor):
    return [_finite_or_zero(v) for r in runs if (v := extractor(r)) is not None]


def _summarize_side(runs, values):
    """
    Give the value, the spread and the number of repetitions of one side of a
    line. The repetitions give their median, the spread of its confidence
    interval, and the number of the values. A stand-in is the median itself:
    it has no spread, and its 'iterations' is the number of the repetitions.
    """
    if _is_stand_in(runs[0]):
        return float(values[0]), None, runs[0]["iterations"]
    value, spread = summarize_sample(values)
    return value, spread, len(values)


def _format_vs_base(old, new, lhs_vals, rhs_vals, ns, utest, utest_alpha):
    """
    Give the 'vs base' entry of a line, what follows it in brackets, and the
    change that gives the entry its colour (None: no colour). 'ns' has the
    number of repetitions of each side. 'utest' tells whether the U test may
    run: it also needs UTEST_MIN_REPETITIONS values on each side.
    """
    n1, n2 = ns
    p_s = f"n={n1}" if n1 == n2 else f"n={n1}+{n2}"
    if utest and min(len(lhs_vals), len(rhs_vals)) >= UTEST_MIN_REPETITIONS:
        pval = mannwhitneyu(lhs_vals, rhs_vals, alternative="two-sided").pvalue
        # Depending on the scipy version, the p-value is NaN if all the
        # values are identical. There is no difference to detect then.
        if math.isnan(pval):
            pval = 1.0
        p_s = f"p={pval:.3f} {p_s}"
        if pval > utest_alpha:
            return "~", f"({p_s})", None
    if old == new:
        return "0.00%", f"({p_s})", 0.0
    if old == 0:
        # The change from zero is unknown, whatever the new value is.
        return "?", f"({p_s})", None
    change = calculate_change(old, new)
    return f"{change:+.2%}", f"({p_s})", change


# The footnotes of a table. A mark of a line refers to one of them.
_MEDIAN_AGGREGATE_NOTE = (
    "At least one input has only the aggregates of this benchmark: its median"
    "\n  aggregate is used (no ±), and there is no U test."
)
_GEOMEAN_VALUES_NOTE = "values must be >0 to compute geomean"
_GEOMEAN_RATIOS_NOTE = "new / old must be >0 to compute geomean"
# The mark of the lines of a pair that lost a memory metric. It has no
# footnote under the table: the memory notice, after the tables, refers to it.
_LOST_MEMORY_MARK = "lost memory metrics"

# The memory metrics: the title of the table, and the field of a run.
_MEMORY_METRICS = (
    ("allocs/op", "allocs_per_iter"),
    ("peak-mem(B)", "max_bytes_used"),
)


def _lost_memory_metrics(lhs, rhs):
    """
    Give the titles of the memory metrics that a pair of benchmarks lost: one
    side is a stand-in without the metric, as the aggregates have no memory
    metrics, and a repetition of the other side has it. Such a metric cannot
    be compared for the pair.
    """

    def is_lost(field):
        return any(
            _is_stand_in(side[0])
            and side[0].get(field) is None
            and any(
                not _is_stand_in(run) and run.get(field) is not None
                for run in other
            )
            for side, other in ((lhs, rhs), (rhs, lhs))
        )

    return [title for title, field in _MEMORY_METRICS if is_lost(field)]


def _get_line_marks(lhs, rhs):
    """
    Give the marks of the lines of a pair of benchmarks. They are the same in
    every table.
    """
    marks = []
    if _has_stand_in(lhs, rhs):
        marks.append(_MEDIAN_AGGREGATE_NOTE)
    if _lost_memory_metrics(lhs, rhs):
        marks.append(_LOST_MEMORY_MARK)
    return marks


def _collect_benchstat_rows(partitions, extractor, fmt_fn, utest, utest_alpha):
    """
    Give the lines of the table of a metric, one per pair of benchmarks that
    have the metric in both inputs: the name, the two values, the 'vs base'
    entry, the change that gives the entry its colour, what follows the entry
    in brackets, and the marks. Also give the two values of every line, for
    the geomean line.
    """
    rows = []
    values = []
    for lhs, rhs in partitions:
        l_vals = _extract_metric_values(lhs, extractor)
        r_vals = _extract_metric_values(rhs, extractor)
        if not l_vals or not r_vals:
            continue
        old, old_spread, n1 = _summarize_side(lhs, l_vals)
        new, new_spread, n2 = _summarize_side(rhs, r_vals)
        old_s = f"{fmt_fn(old)} ± {old_spread}" if old_spread else fmt_fn(old)
        new_s = f"{fmt_fn(new)} ± {new_spread}" if new_spread else fmt_fn(new)
        # The U test needs the repetitions of both sides.
        may_utest = utest and not _has_stand_in(lhs, rhs)
        delta_s, p_s, chg = _format_vs_base(
            old, new, l_vals, r_vals, (n1, n2), may_utest, utest_alpha
        )
        marks = _get_line_marks(lhs, rhs)
        rows.append((lhs[0]["name"], old_s, new_s, delta_s, chg, p_s, marks))
        values.append((old, new))
    return rows, values


def _geomean(values):
    """
    Give the geometric mean of the values, or None if there is none: a value
    is zero or below.
    """
    return float(gmean(values)) if min(values) > 0 else None


def _geomean_change(values):
    """
    Give the change of the geomean line, and the marks that say why there is
    none: the change is the geometric mean of new / old of all the lines,
    minus one. Two equal values, zeroes included, have a ratio of one.
    """
    if any(old == 0 and new != 0 for old, new in values):
        # The change of a line from zero is unknown, and so is this one. Like
        # in benchstat, no footnote says so.
        return None, []
    ratios = [1.0 if old == new else new / old for old, new in values]
    if min(ratios) <= 0:
        return None, [_GEOMEAN_RATIOS_NOTE]
    return float(gmean(ratios)) - 1.0, []


def _format_geomean_line(values, fmt_fn):
    """
    Give the geomean line of a table, like a line of
    _collect_benchstat_rows(), from the two values of every line. A side with
    a value of zero or below has no geomean, and a mark instead. The marks are
    in the order of their places: the one of the baseline stands in the cell
    of its value, and the ones of the contender follow the change.
    """
    gm_old = _geomean([old for old, _ in values])
    gm_new = _geomean([new for _, new in values])
    change, marks = _geomean_change(values)
    if gm_new is None:
        marks = [_GEOMEAN_VALUES_NOTE, *marks]
    if gm_old is None:
        marks = [_GEOMEAN_VALUES_NOTE, *marks]
    return (
        "geomean",
        "" if gm_old is None else fmt_fn(gm_old),
        "" if gm_new is None else fmt_fn(gm_new),
        "?" if change is None else f"{change:+.2%}",
        change,
        "",
        marks,
    )


_SUPERSCRIPT_DIGITS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


def _number_marks(marks):
    """
    Give each mark of a table its number, a superscript, in the order of
    first use: a mark that is used again keeps its number.
    """
    return {
        mark: str(number).translate(_SUPERSCRIPT_DIGITS)
        for number, mark in enumerate(dict.fromkeys(marks), start=1)
    }


def _format_footnotes(numbers):
    """
    Give the footnotes of the marks of a table, in the order of their
    numbers.
    """
    return [
        line
        for mark, number in numbers.items()
        if mark != _LOST_MEMORY_MARK
        for line in f"{number} {mark}".split("\n")
    ]


def _format_benchstat_line(row, widths, numbers, use_color):
    """
    Give a line of a table: the cells of the row in their columns, then what
    follows the change in brackets, then the numbers of the marks.
    """
    name, old_s, new_s, delta_s, chg, p_s, marks = row
    name_w, col_w, chg_w = widths
    marks = [numbers[mark] for mark in marks]
    if not old_s:
        # Only the geomean line can lack the value of the baseline: the mark
        # that says why stands in the empty cell.
        old_s, *marks = marks
    line = color_format(
        use_color,
        "{}{:<{}s}{endc}  {:>{}s}  {:>{}s}  {}{:>{}s}{endc}",
        BC_HEADER,
        name,
        name_w,
        old_s,
        col_w,
        new_s,
        col_w,
        get_color(chg),
        delta_s,
        chg_w,
        endc=BC_ENDC,
    )
    return " ".join(filter(None, (line, p_s, *marks)))


def _render_benchstat_table(title, rows, values, fmt_fn, use_color):
    """
    Give the lines of a table: the header, the line of every benchmark, the
    geomean line if there is more than one benchmark, and the footnotes. Also
    give the number of each mark of the table.
    """
    name_w = max(len("geomean"), *(len(r[0]) for r in rows))
    col_w = max(len(title), *(max(len(r[1]), len(r[2])) for r in rows))
    if len(rows) > 1:
        rows = [*rows, _format_geomean_line(values, fmt_fn)]
    # The change column is as wide as its widest entry.
    widths = (name_w, col_w, max(8, *(len(r[3]) for r in rows)))
    numbers = _number_marks(mark for r in rows for mark in r[6])
    header = (
        f"{'name':<{name_w}s}  {title:>{col_w}s}  {title:>{col_w}s}  vs base"
    )
    lines = [
        header,
        *(_format_benchstat_line(r, widths, numbers, use_color) for r in rows),
        *_format_footnotes(numbers),
    ]
    return lines, numbers


# The numeric fields that the JSON reporter itself writes for a run. Any other
# numeric field is a user counter, e.g. one of --benchmark_perf_counters.
_NON_COUNTER_FIELDS = frozenset(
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


def _get_counter_names(runs):
    """
    While *keeping* the order, give the names of all the user counters
    reported by the given runs.
    """
    return list(
        dict.fromkeys(
            key
            for run in runs
            for key, value in run.items()
            if key not in _NON_COUNTER_FIELDS
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        )
    )


def _get_benchstat_metrics(partitions):
    """
    Give the metrics of the tables, in the order of the tables: the title,
    how to get the value of a run (None if the run does not have the metric),
    and how to format a value.
    """
    counters = intersect(
        _get_counter_names(run for lhs, _ in partitions for run in lhs),
        _get_counter_names(run for _, rhs in partitions for run in rhs),
    )
    metrics = [
        (
            "cpu/op",
            lambda r: get_timedelta_field_as_seconds(r, "cpu_time"),
            format_time_s,
        ),
        (
            "time/op",
            lambda r: get_timedelta_field_as_seconds(r, "real_time"),
            format_time_s,
        ),
    ]
    metrics += [
        (name, lambda r, name=name: r.get(name), format_with_suffix)
        for name in counters
    ]
    metrics += [
        ("allocs/op", lambda r: r.get("allocs_per_iter"), format_with_suffix),
        ("peak-mem(B)", lambda r: r.get("max_bytes_used"), format_with_suffix),
    ]
    return metrics


def _render_benchstat_tables(partitions, utest, utest_alpha, use_color):
    """
    Give the lines of the tables, with a blank line between two tables: one
    table per metric that a pair of benchmarks has in both inputs. Also give
    the number of the mark of the lost memory metrics, if a line has it: it
    is the same in every table.
    """
    output_strs = []
    memory_number = None
    for title, extractor, fmt_fn in _get_benchstat_metrics(partitions):
        rows, values = _collect_benchstat_rows(
            partitions, extractor, fmt_fn, utest, utest_alpha
        )
        if rows:
            if output_strs:
                output_strs.append("")
            lines, numbers = _render_benchstat_table(
                title, rows, values, fmt_fn, use_color
            )
            output_strs.extend(lines)
            memory_number = numbers.get(_LOST_MEMORY_MARK, memory_number)
    return output_strs, memory_number


def _format_memory_notice(partitions, number):
    """
    Give the notice about the memory metrics that pairs of benchmarks lost.
    The lines of these pairs have the mark of the given number.
    """
    lost = {
        title
        for lhs, rhs in partitions
        for title in _lost_memory_metrics(lhs, rhs)
    }
    if not lost:
        return []
    titles = [title for title, _ in _MEMORY_METRICS if title in lost]
    verb = "is" if len(titles) == 1 else "are"
    return [
        f"{' and '.join(titles)} {verb} not compared for the benchmarks"
        f" marked {number}:",
        "aggregates have no memory metrics.",
    ]


def _format_partly_compared_notice(names):
    if not names:
        return []
    return [
        "Some repetitions were left out, because their time unit differs:",
        *(f"  {name}" for name in names),
    ]


def _format_not_compared_notice(not_compared):
    if not not_compared:
        return []
    return [
        "Not compared:",
        *(f"  {name} ({reason})" for name, reason in not_compared),
    ]


def print_benchstat_report(
    json1, json2, utest=True, utest_alpha=0.05, use_color=True
):
    """
    Format benchmark comparisons as compact benchstat per-metric tables
    (cpu/op, time/op, one per user counter reported by both inputs,
    allocs/op, peak-mem(B)) with median ± 95% CI, Mann-Whitney U-test
    p-values, and geomean. A benchmark that only has the aggregates in an
    input is compared by its median aggregate. The tables are followed by
    notices about what was left out of the comparison.
    """
    assert utest is True or utest is False
    prepared1, states1 = _prepare_benchstat_input(json1)
    prepared2, states2 = _prepare_benchstat_input(json2)
    partitions = partition_benchmarks(prepared1, prepared2)
    output_strs, memory_number = _render_benchstat_tables(
        partitions, utest, utest_alpha, use_color
    )
    if not output_strs:
        output_strs.append("No benchmarks to compare.")
    notices = [
        _format_memory_notice(partitions, memory_number),
        _format_partly_compared_notice(
            _list_partly_compared(states1, states2, partitions)
        ),
        _format_not_compared_notice(
            _list_not_compared(states1, states2, partitions)
        ),
    ]
    for notice in notices:
        if notice:
            output_strs += ["", *notice]
    return output_strs


###############################################################################
# Unit tests


class TestGetUniqueBenchmarkNames(unittest.TestCase):
    def load_results(self):
        import json

        testInputs = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), "Inputs"
        )
        testOutput = os.path.join(testInputs, "test3_run0.json")
        with open(testOutput) as f:
            json = json.load(f)
        return json

    def test_basic(self):
        expect_lines = [
            "BM_One",
            "BM_Two",
            "short",  # These two are not sorted
            "medium",  # These two are not sorted
        ]
        json = self.load_results()
        output_lines = get_unique_benchmark_names(json)
        print("\n")
        print("\n".join(output_lines))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            self.assertEqual(expect_lines[i], output_line)


class TestReportDifference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load_results():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput1 = os.path.join(testInputs, "test1_run1.json")
            testOutput2 = os.path.join(testInputs, "test1_run2.json")
            with open(testOutput1) as f:
                json1 = json.load(f)
            with open(testOutput2) as f:
                json2 = json.load(f)
            return json1, json2

        json1, json2 = load_results()
        cls.json_diff_report = get_difference_report(json1, json2)

    def test_json_diff_report_pretty_printing(self):
        expect_lines = [
            ["BM_SameTimes", "+0.0000", "+0.0000", "10", "10", "10", "10"],
            ["BM_2xFaster", "-0.5000", "-0.5000", "50", "25", "50", "25"],
            ["BM_2xSlower", "+1.0000", "+1.0000", "50", "100", "50", "100"],
            [
                "BM_1PercentFaster",
                "-0.0100",
                "-0.0100",
                "100",
                "99",
                "100",
                "99",
            ],
            [
                "BM_1PercentSlower",
                "+0.0100",
                "+0.0100",
                "100",
                "101",
                "100",
                "101",
            ],
            [
                "BM_10PercentFaster",
                "-0.1000",
                "-0.1000",
                "100",
                "90",
                "100",
                "90",
            ],
            [
                "BM_10PercentSlower",
                "+0.1000",
                "+0.1000",
                "100",
                "110",
                "100",
                "110",
            ],
            [
                "BM_100xSlower",
                "+99.0000",
                "+99.0000",
                "100",
                "10000",
                "100",
                "10000",
            ],
            [
                "BM_100xFaster",
                "-0.9900",
                "-0.9900",
                "10000",
                "100",
                "10000",
                "100",
            ],
            [
                "BM_10PercentCPUToTime",
                "+0.1000",
                "-0.1000",
                "100",
                "110",
                "100",
                "90",
            ],
            ["BM_ThirdFaster", "-0.3333", "-0.3334", "100", "67", "100", "67"],
            ["BM_NotBadTimeUnit", "-0.9000", "+0.2000", "0", "0", "0", "1"],
            ["BM_hasLabel", "+0.0000", "+0.0000", "1", "1", "1", "1"],
            ["OVERALL_GEOMEAN", "-0.8113", "-0.7779", "0", "0", "0", "0"],
        ]
        output_lines_with_header = print_difference_report(
            self.json_diff_report, use_color=False
        )
        output_lines = output_lines_with_header[2:]
        print("\n")
        print("\n".join(output_lines_with_header))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            parts = [x for x in output_line.split(" ") if x]
            self.assertEqual(len(parts), 7)
            self.assertEqual(expect_lines[i], parts)

    def test_json_diff_report_output(self):
        expected_output = [
            {
                "name": "BM_SameTimes",
                "label": "",
                "measurements": [
                    {
                        "time": 0.0000,
                        "cpu": 0.0000,
                        "real_time": 10,
                        "real_time_other": 10,
                        "cpu_time": 10,
                        "cpu_time_other": 10,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_2xFaster",
                "label": "",
                "measurements": [
                    {
                        "time": -0.5000,
                        "cpu": -0.5000,
                        "real_time": 50,
                        "real_time_other": 25,
                        "cpu_time": 50,
                        "cpu_time_other": 25,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_2xSlower",
                "label": "",
                "measurements": [
                    {
                        "time": 1.0000,
                        "cpu": 1.0000,
                        "real_time": 50,
                        "real_time_other": 100,
                        "cpu_time": 50,
                        "cpu_time_other": 100,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_1PercentFaster",
                "label": "",
                "measurements": [
                    {
                        "time": -0.0100,
                        "cpu": -0.0100,
                        "real_time": 100,
                        "real_time_other": 98.9999999,
                        "cpu_time": 100,
                        "cpu_time_other": 98.9999999,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_1PercentSlower",
                "label": "",
                "measurements": [
                    {
                        "time": 0.0100,
                        "cpu": 0.0100,
                        "real_time": 100,
                        "real_time_other": 101,
                        "cpu_time": 100,
                        "cpu_time_other": 101,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_10PercentFaster",
                "label": "",
                "measurements": [
                    {
                        "time": -0.1000,
                        "cpu": -0.1000,
                        "real_time": 100,
                        "real_time_other": 90,
                        "cpu_time": 100,
                        "cpu_time_other": 90,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_10PercentSlower",
                "label": "",
                "measurements": [
                    {
                        "time": 0.1000,
                        "cpu": 0.1000,
                        "real_time": 100,
                        "real_time_other": 110,
                        "cpu_time": 100,
                        "cpu_time_other": 110,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_100xSlower",
                "label": "",
                "measurements": [
                    {
                        "time": 99.0000,
                        "cpu": 99.0000,
                        "real_time": 100,
                        "real_time_other": 10000,
                        "cpu_time": 100,
                        "cpu_time_other": 10000,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_100xFaster",
                "label": "",
                "measurements": [
                    {
                        "time": -0.9900,
                        "cpu": -0.9900,
                        "real_time": 10000,
                        "real_time_other": 100,
                        "cpu_time": 10000,
                        "cpu_time_other": 100,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_10PercentCPUToTime",
                "label": "",
                "measurements": [
                    {
                        "time": 0.1000,
                        "cpu": -0.1000,
                        "real_time": 100,
                        "real_time_other": 110,
                        "cpu_time": 100,
                        "cpu_time_other": 90,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_ThirdFaster",
                "label": "",
                "measurements": [
                    {
                        "time": -0.3333,
                        "cpu": -0.3334,
                        "real_time": 100,
                        "real_time_other": 67,
                        "cpu_time": 100,
                        "cpu_time_other": 67,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_NotBadTimeUnit",
                "label": "",
                "measurements": [
                    {
                        "time": -0.9000,
                        "cpu": 0.2000,
                        "real_time": 0.4,
                        "real_time_other": 0.04,
                        "cpu_time": 0.5,
                        "cpu_time_other": 0.6,
                    }
                ],
                "time_unit": "s",
                "utest": {},
            },
            {
                "name": "BM_hasLabel",
                "label": "a label",
                "measurements": [
                    {
                        "time": 0.0000,
                        "cpu": 0.0000,
                        "real_time": 1,
                        "real_time_other": 1,
                        "cpu_time": 1,
                        "cpu_time_other": 1,
                    }
                ],
                "time_unit": "s",
                "utest": {},
            },
            {
                "name": "OVERALL_GEOMEAN",
                "label": "",
                "measurements": [
                    {
                        "real_time": 3.1622776601683826e-06,
                        "cpu_time": 3.2130844755623912e-06,
                        "real_time_other": 1.9768988699420897e-07,
                        "cpu_time_other": 2.397447755209533e-07,
                        "time": -0.8112976497120911,
                        "cpu": -0.7778551721181174,
                    }
                ],
                "time_unit": "s",
                "run_type": "aggregate",
                "aggregate_name": "geomean",
                "utest": {},
            },
        ]
        self.assertEqual(len(self.json_diff_report), len(expected_output))
        for out, expected in zip(
            self.json_diff_report, expected_output, strict=True
        ):
            self.assertEqual(out["name"], expected["name"])
            self.assertEqual(out["label"], expected["label"])
            self.assertEqual(out["time_unit"], expected["time_unit"])
            assert_utest(self, out, expected)
            assert_measurements(self, out, expected)


class TestReportDifferenceBetweenFamilies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load_result():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput = os.path.join(testInputs, "test2_run.json")
            with open(testOutput) as f:
                json = json.load(f)
            return json

        json = load_result()
        json1 = filter_benchmark(json, "BM_Z.ro", ".")
        json2 = filter_benchmark(json, "BM_O.e", ".")
        cls.json_diff_report = get_difference_report(json1, json2)

    def test_json_diff_report_pretty_printing(self):
        expect_lines = [
            [".", "-0.5000", "-0.5000", "10", "5", "10", "5"],
            ["./4", "-0.5000", "-0.5000", "40", "20", "40", "20"],
            ["Prefix/.", "-0.5000", "-0.5000", "20", "10", "20", "10"],
            ["Prefix/./3", "-0.5000", "-0.5000", "30", "15", "30", "15"],
            ["OVERALL_GEOMEAN", "-0.5000", "-0.5000", "0", "0", "0", "0"],
        ]
        output_lines_with_header = print_difference_report(
            self.json_diff_report, use_color=False
        )
        output_lines = output_lines_with_header[2:]
        print("\n")
        print("\n".join(output_lines_with_header))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            parts = [x for x in output_line.split(" ") if x]
            self.assertEqual(len(parts), 7)
            self.assertEqual(expect_lines[i], parts)

    def test_json_diff_report(self):
        expected_output = [
            {
                "name": ".",
                "measurements": [
                    {
                        "time": -0.5,
                        "cpu": -0.5,
                        "real_time": 10,
                        "real_time_other": 5,
                        "cpu_time": 10,
                        "cpu_time_other": 5,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "./4",
                "measurements": [
                    {
                        "time": -0.5,
                        "cpu": -0.5,
                        "real_time": 40,
                        "real_time_other": 20,
                        "cpu_time": 40,
                        "cpu_time_other": 20,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "Prefix/.",
                "measurements": [
                    {
                        "time": -0.5,
                        "cpu": -0.5,
                        "real_time": 20,
                        "real_time_other": 10,
                        "cpu_time": 20,
                        "cpu_time_other": 10,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "Prefix/./3",
                "measurements": [
                    {
                        "time": -0.5,
                        "cpu": -0.5,
                        "real_time": 30,
                        "real_time_other": 15,
                        "cpu_time": 30,
                        "cpu_time_other": 15,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "OVERALL_GEOMEAN",
                "measurements": [
                    {
                        "real_time": 2.213363839400641e-08,
                        "cpu_time": 2.213363839400641e-08,
                        "real_time_other": 1.1066819197003185e-08,
                        "cpu_time_other": 1.1066819197003185e-08,
                        "time": -0.5000000000000009,
                        "cpu": -0.5000000000000009,
                    }
                ],
                "time_unit": "s",
                "run_type": "aggregate",
                "aggregate_name": "geomean",
                "utest": {},
            },
        ]
        self.assertEqual(len(self.json_diff_report), len(expected_output))
        for out, expected in zip(
            self.json_diff_report, expected_output, strict=True
        ):
            self.assertEqual(out["name"], expected["name"])
            self.assertEqual(out["time_unit"], expected["time_unit"])
            assert_utest(self, out, expected)
            assert_measurements(self, out, expected)


class TestReportDifferenceWithUTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load_results():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput1 = os.path.join(testInputs, "test3_run0.json")
            testOutput2 = os.path.join(testInputs, "test3_run1.json")
            with open(testOutput1) as f:
                json1 = json.load(f)
            with open(testOutput2) as f:
                json2 = json.load(f)
            return json1, json2

        json1, json2 = load_results()
        cls.json_diff_report = get_difference_report(json1, json2, utest=True)

    def test_json_diff_report_pretty_printing(self):
        expect_lines = [
            ["BM_One", "-0.1000", "+0.1000", "10", "9", "100", "110"],
            ["BM_Two", "+0.1111", "-0.0111", "9", "10", "90", "89"],
            ["BM_Two", "-0.1250", "-0.1628", "8", "7", "86", "72"],
            [
                "BM_Two_pvalue",
                "1.0000",
                "0.6667",
                "U",
                "Test,",
                "Repetitions:",
                "2",
                "vs",
                "2.",
                "WARNING:",
                "Results",
                "unreliable!",
                "9+",
                "repetitions",
                "recommended.",
            ],
            ["short", "-0.1250", "-0.0625", "8", "7", "80", "75"],
            ["short", "-0.4325", "-0.1351", "8", "5", "77", "67"],
            [
                "short_pvalue",
                "0.7671",
                "0.2000",
                "U",
                "Test,",
                "Repetitions:",
                "2",
                "vs",
                "3.",
                "WARNING:",
                "Results",
                "unreliable!",
                "9+",
                "repetitions",
                "recommended.",
            ],
            ["medium", "-0.3750", "-0.3375", "8", "5", "80", "53"],
            ["OVERALL_GEOMEAN", "+1.6405", "-0.6985", "0", "0", "0", "0"],
        ]
        output_lines_with_header = print_difference_report(
            self.json_diff_report, utest=True, utest_alpha=0.05, use_color=False
        )
        output_lines = output_lines_with_header[2:]
        print("\n")
        print("\n".join(output_lines_with_header))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            parts = [x for x in output_line.split(" ") if x]
            self.assertEqual(expect_lines[i], parts)

    def test_json_diff_report_pretty_printing_aggregates_only(self):
        expect_lines = [
            ["BM_One", "-0.1000", "+0.1000", "10", "9", "100", "110"],
            [
                "BM_Two_pvalue",
                "1.0000",
                "0.6667",
                "U",
                "Test,",
                "Repetitions:",
                "2",
                "vs",
                "2.",
                "WARNING:",
                "Results",
                "unreliable!",
                "9+",
                "repetitions",
                "recommended.",
            ],
            ["short", "-0.1250", "-0.0625", "8", "7", "80", "75"],
            ["short", "-0.4325", "-0.1351", "8", "5", "77", "67"],
            [
                "short_pvalue",
                "0.7671",
                "0.2000",
                "U",
                "Test,",
                "Repetitions:",
                "2",
                "vs",
                "3.",
                "WARNING:",
                "Results",
                "unreliable!",
                "9+",
                "repetitions",
                "recommended.",
            ],
            ["OVERALL_GEOMEAN", "+1.6405", "-0.6985", "0", "0", "0", "0"],
        ]
        output_lines_with_header = print_difference_report(
            self.json_diff_report,
            include_aggregates_only=True,
            utest=True,
            utest_alpha=0.05,
            use_color=False,
        )
        output_lines = output_lines_with_header[2:]
        print("\n")
        print("\n".join(output_lines_with_header))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            parts = [x for x in output_line.split(" ") if x]
            self.assertEqual(expect_lines[i], parts)

    def test_json_diff_report(self):
        expected_output = [
            {
                "name": "BM_One",
                "measurements": [
                    {
                        "time": -0.1,
                        "cpu": 0.1,
                        "real_time": 10,
                        "real_time_other": 9,
                        "cpu_time": 100,
                        "cpu_time_other": 110,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_Two",
                "measurements": [
                    {
                        "time": 0.1111111111111111,
                        "cpu": -0.011111111111111112,
                        "real_time": 9,
                        "real_time_other": 10,
                        "cpu_time": 90,
                        "cpu_time_other": 89,
                    },
                    {
                        "time": -0.125,
                        "cpu": -0.16279069767441862,
                        "real_time": 8,
                        "real_time_other": 7,
                        "cpu_time": 86,
                        "cpu_time_other": 72,
                    },
                ],
                "time_unit": "ns",
                "utest": {
                    "have_optimal_repetitions": False,
                    "cpu_pvalue": 0.6666666666666666,
                    "time_pvalue": 1.0,
                },
            },
            {
                "name": "short",
                "measurements": [
                    {
                        "time": -0.125,
                        "cpu": -0.0625,
                        "real_time": 8,
                        "real_time_other": 7,
                        "cpu_time": 80,
                        "cpu_time_other": 75,
                    },
                    {
                        "time": -0.4325,
                        "cpu": -0.13506493506493514,
                        "real_time": 8,
                        "real_time_other": 4.54,
                        "cpu_time": 77,
                        "cpu_time_other": 66.6,
                    },
                ],
                "time_unit": "ns",
                "utest": {
                    "have_optimal_repetitions": False,
                    "cpu_pvalue": 0.2,
                    "time_pvalue": 0.7670968684102772,
                },
            },
            {
                "name": "medium",
                "measurements": [
                    {
                        "time": -0.375,
                        "cpu": -0.3375,
                        "real_time": 8,
                        "real_time_other": 5,
                        "cpu_time": 80,
                        "cpu_time_other": 53,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "OVERALL_GEOMEAN",
                "measurements": [
                    {
                        "real_time": 8.48528137423858e-09,
                        "cpu_time": 8.441336246629233e-08,
                        "real_time_other": 2.2405267593145244e-08,
                        "cpu_time_other": 2.5453661413660466e-08,
                        "time": 1.6404861082353634,
                        "cpu": -0.6984640740519662,
                    }
                ],
                "time_unit": "s",
                "run_type": "aggregate",
                "aggregate_name": "geomean",
                "utest": {},
            },
        ]
        self.assertEqual(len(self.json_diff_report), len(expected_output))
        for out, expected in zip(
            self.json_diff_report, expected_output, strict=True
        ):
            self.assertEqual(out["name"], expected["name"])
            self.assertEqual(out["time_unit"], expected["time_unit"])
            assert_utest(self, out, expected)
            assert_measurements(self, out, expected)


class TestReportDifferenceWithUTestWhileDisplayingAggregatesOnly(
    unittest.TestCase
):
    @classmethod
    def setUpClass(cls):
        def load_results():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput1 = os.path.join(testInputs, "test3_run0.json")
            testOutput2 = os.path.join(testInputs, "test3_run1.json")
            with open(testOutput1) as f:
                json1 = json.load(f)
            with open(testOutput2) as f:
                json2 = json.load(f)
            return json1, json2

        json1, json2 = load_results()
        cls.json_diff_report = get_difference_report(json1, json2, utest=True)

    def test_json_diff_report_pretty_printing(self):
        expect_lines = [
            ["BM_One", "-0.1000", "+0.1000", "10", "9", "100", "110"],
            ["BM_Two", "+0.1111", "-0.0111", "9", "10", "90", "89"],
            ["BM_Two", "-0.1250", "-0.1628", "8", "7", "86", "72"],
            [
                "BM_Two_pvalue",
                "1.0000",
                "0.6667",
                "U",
                "Test,",
                "Repetitions:",
                "2",
                "vs",
                "2.",
                "WARNING:",
                "Results",
                "unreliable!",
                "9+",
                "repetitions",
                "recommended.",
            ],
            ["short", "-0.1250", "-0.0625", "8", "7", "80", "75"],
            ["short", "-0.4325", "-0.1351", "8", "5", "77", "67"],
            [
                "short_pvalue",
                "0.7671",
                "0.2000",
                "U",
                "Test,",
                "Repetitions:",
                "2",
                "vs",
                "3.",
                "WARNING:",
                "Results",
                "unreliable!",
                "9+",
                "repetitions",
                "recommended.",
            ],
            ["medium", "-0.3750", "-0.3375", "8", "5", "80", "53"],
            ["OVERALL_GEOMEAN", "+1.6405", "-0.6985", "0", "0", "0", "0"],
        ]
        output_lines_with_header = print_difference_report(
            self.json_diff_report, utest=True, utest_alpha=0.05, use_color=False
        )
        output_lines = output_lines_with_header[2:]
        print("\n")
        print("\n".join(output_lines_with_header))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            parts = [x for x in output_line.split(" ") if x]
            self.assertEqual(expect_lines[i], parts)

    def test_json_diff_report(self):
        expected_output = [
            {
                "name": "BM_One",
                "measurements": [
                    {
                        "time": -0.1,
                        "cpu": 0.1,
                        "real_time": 10,
                        "real_time_other": 9,
                        "cpu_time": 100,
                        "cpu_time_other": 110,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            },
            {
                "name": "BM_Two",
                "measurements": [
                    {
                        "time": 0.1111111111111111,
                        "cpu": -0.011111111111111112,
                        "real_time": 9,
                        "real_time_other": 10,
                        "cpu_time": 90,
                        "cpu_time_other": 89,
                    },
                    {
                        "time": -0.125,
                        "cpu": -0.16279069767441862,
                        "real_time": 8,
                        "real_time_other": 7,
                        "cpu_time": 86,
                        "cpu_time_other": 72,
                    },
                ],
                "time_unit": "ns",
                "utest": {
                    "have_optimal_repetitions": False,
                    "cpu_pvalue": 0.6666666666666666,
                    "time_pvalue": 1.0,
                },
            },
            {
                "name": "short",
                "measurements": [
                    {
                        "time": -0.125,
                        "cpu": -0.0625,
                        "real_time": 8,
                        "real_time_other": 7,
                        "cpu_time": 80,
                        "cpu_time_other": 75,
                    },
                    {
                        "time": -0.4325,
                        "cpu": -0.13506493506493514,
                        "real_time": 8,
                        "real_time_other": 4.54,
                        "cpu_time": 77,
                        "cpu_time_other": 66.6,
                    },
                ],
                "time_unit": "ns",
                "utest": {
                    "have_optimal_repetitions": False,
                    "cpu_pvalue": 0.2,
                    "time_pvalue": 0.7670968684102772,
                },
            },
            {
                "name": "medium",
                "measurements": [
                    {
                        "real_time_other": 5,
                        "cpu_time": 80,
                        "time": -0.375,
                        "real_time": 8,
                        "cpu_time_other": 53,
                        "cpu": -0.3375,
                    }
                ],
                "utest": {},
                "time_unit": "ns",
                "aggregate_name": "",
            },
            {
                "name": "OVERALL_GEOMEAN",
                "measurements": [
                    {
                        "real_time": 8.48528137423858e-09,
                        "cpu_time": 8.441336246629233e-08,
                        "real_time_other": 2.2405267593145244e-08,
                        "cpu_time_other": 2.5453661413660466e-08,
                        "time": 1.6404861082353634,
                        "cpu": -0.6984640740519662,
                    }
                ],
                "time_unit": "s",
                "run_type": "aggregate",
                "aggregate_name": "geomean",
                "utest": {},
            },
        ]
        self.assertEqual(len(self.json_diff_report), len(expected_output))
        for out, expected in zip(
            self.json_diff_report, expected_output, strict=True
        ):
            self.assertEqual(out["name"], expected["name"])
            self.assertEqual(out["time_unit"], expected["time_unit"])
            assert_utest(self, out, expected)
            assert_measurements(self, out, expected)


class TestReportDifferenceForPercentageAggregates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load_results():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput1 = os.path.join(testInputs, "test4_run0.json")
            testOutput2 = os.path.join(testInputs, "test4_run1.json")
            with open(testOutput1) as f:
                json1 = json.load(f)
            with open(testOutput2) as f:
                json2 = json.load(f)
            return json1, json2

        json1, json2 = load_results()
        cls.json_diff_report = get_difference_report(json1, json2, utest=True)

    def test_json_diff_report_pretty_printing(self):
        expect_lines = [["whocares", "-0.5000", "+0.5000", "0", "0", "0", "0"]]
        output_lines_with_header = print_difference_report(
            self.json_diff_report, utest=True, utest_alpha=0.05, use_color=False
        )
        output_lines = output_lines_with_header[2:]
        print("\n")
        print("\n".join(output_lines_with_header))
        self.assertEqual(len(output_lines), len(expect_lines))
        for i, output_line in enumerate(output_lines):
            parts = [x for x in output_line.split(" ") if x]
            self.assertEqual(expect_lines[i], parts)

    def test_json_diff_report(self):
        expected_output = [
            {
                "name": "whocares",
                "measurements": [
                    {
                        "time": -0.5,
                        "cpu": 0.5,
                        "real_time": 0.01,
                        "real_time_other": 0.005,
                        "cpu_time": 0.10,
                        "cpu_time_other": 0.15,
                    }
                ],
                "time_unit": "ns",
                "utest": {},
            }
        ]
        self.assertEqual(len(self.json_diff_report), len(expected_output))
        for out, expected in zip(
            self.json_diff_report, expected_output, strict=True
        ):
            self.assertEqual(out["name"], expected["name"])
            self.assertEqual(out["time_unit"], expected["time_unit"])
            assert_utest(self, out, expected)
            assert_measurements(self, out, expected)


class TestReportSorting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def load_result():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput = os.path.join(testInputs, "test4_run.json")
            with open(testOutput) as f:
                json = json.load(f)
            return json

        cls.json = load_result()

    def test_json_diff_report_pretty_printing(self):
        import util

        expected_names = [
            "99 family 0 instance 0 repetition 0",
            "98 family 0 instance 0 repetition 1",
            "97 family 0 instance 0 aggregate",
            "96 family 0 instance 1 repetition 0",
            "95 family 0 instance 1 repetition 1",
            "94 family 0 instance 1 aggregate",
            "93 family 1 instance 0 repetition 0",
            "92 family 1 instance 0 repetition 1",
            "91 family 1 instance 0 aggregate",
            "90 family 1 instance 1 repetition 0",
            "89 family 1 instance 1 repetition 1",
            "88 family 1 instance 1 aggregate",
        ]

        for _n in range(len(self.json["benchmarks"]) ** 2):
            random.shuffle(self.json["benchmarks"])
            sorted_benchmarks = util.sort_benchmark_results(self.json)[
                "benchmarks"
            ]
            self.assertEqual(len(expected_names), len(sorted_benchmarks))
            for out, expected in zip(
                sorted_benchmarks, expected_names, strict=True
            ):
                self.assertEqual(out["name"], expected)


class TestReportDifferenceWithUTestWhileDisplayingAggregatesOnly2(
    unittest.TestCase
):
    @classmethod
    def setUpClass(cls):
        def load_results():
            import json

            testInputs = os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "Inputs"
            )
            testOutput1 = os.path.join(testInputs, "test5_run0.json")
            testOutput2 = os.path.join(testInputs, "test5_run1.json")
            with open(testOutput1) as f:
                json1 = json.load(f)
                json1["benchmarks"] = [
                    json1["benchmarks"][0] for i in range(1000)
                ]
            with open(testOutput2) as f:
                json2 = json.load(f)
                json2["benchmarks"] = [
                    json2["benchmarks"][0] for i in range(1000)
                ]
            return json1, json2

        json1, json2 = load_results()
        cls.json_diff_report = get_difference_report(json1, json2, utest=True)

    def test_json_diff_report_pretty_printing(self):
        expect_line = [
            "BM_ManyRepetitions_pvalue",
            "0.0000",
            "0.0000",
            "U",
            "Test,",
            "Repetitions:",
            "1000",
            "vs",
            "1000",
        ]
        output_lines_with_header = print_difference_report(
            self.json_diff_report, utest=True, utest_alpha=0.05, use_color=False
        )
        output_lines = output_lines_with_header[2:]
        found = False
        for output_line in output_lines:
            parts = [x for x in output_line.split(" ") if x]
            found = expect_line == parts
            if found:
                break
        self.assertTrue(found)

    def test_json_diff_report(self):
        expected_output = [
            {
                "name": "BM_ManyRepetitions",
                "label": "",
                "time_unit": "s",
                "run_type": "",
                "aggregate_name": "",
                "utest": {
                    "have_optimal_repetitions": True,
                    "cpu_pvalue": 0.0,
                    "time_pvalue": 0.0,
                    "nr_of_repetitions": 1000,
                    "nr_of_repetitions_other": 1000,
                },
            },
            {
                "name": "OVERALL_GEOMEAN",
                "label": "",
                "measurements": [
                    {
                        "real_time": 1.0,
                        "cpu_time": 1000.000000000069,
                        "real_time_other": 1000.000000000069,
                        "cpu_time_other": 1.0,
                        "time": 999.000000000069,
                        "cpu": -0.9990000000000001,
                    }
                ],
                "time_unit": "s",
                "run_type": "aggregate",
                "aggregate_name": "geomean",
                "utest": {},
            },
        ]
        self.assertEqual(len(self.json_diff_report), len(expected_output))
        for out, expected in zip(
            self.json_diff_report, expected_output, strict=True
        ):
            self.assertEqual(out["name"], expected["name"])
            self.assertEqual(out["time_unit"], expected["time_unit"])
            assert_utest(self, out, expected)


def assert_utest(unittest_instance, lhs, rhs):
    if lhs["utest"]:
        unittest_instance.assertAlmostEqual(
            lhs["utest"]["cpu_pvalue"], rhs["utest"]["cpu_pvalue"]
        )
        unittest_instance.assertAlmostEqual(
            lhs["utest"]["time_pvalue"], rhs["utest"]["time_pvalue"]
        )
        unittest_instance.assertEqual(
            lhs["utest"]["have_optimal_repetitions"],
            rhs["utest"]["have_optimal_repetitions"],
        )
    else:
        # lhs is empty. assert if rhs is not.
        unittest_instance.assertEqual(lhs["utest"], rhs["utest"])


def assert_measurements(unittest_instance, lhs, rhs):
    for m1, m2 in zip(lhs["measurements"], rhs["measurements"], strict=False):
        unittest_instance.assertEqual(m1["real_time"], m2["real_time"])
        unittest_instance.assertEqual(m1["cpu_time"], m2["cpu_time"])
        # m1['time'] and m1['cpu'] hold values which are being calculated,
        # and therefore we must use almost-equal pattern.
        unittest_instance.assertAlmostEqual(m1["time"], m2["time"], places=4)
        unittest_instance.assertAlmostEqual(m1["cpu"], m2["cpu"], places=4)


class TestBenchstatFormatHelpers(unittest.TestCase):
    def test_get_color(self):
        self.assertIs(get_color(None), BC_NONE)
        self.assertIs(get_color(0.06), BC_FAIL)
        self.assertIs(get_color(0.0), BC_WHITE)
        self.assertIs(get_color(-0.08), BC_CYAN)

    def test_format_with_suffix(self):
        self.assertEqual(format_with_suffix(None), "N/A")
        self.assertEqual(format_with_suffix(0), "0.000")
        self.assertEqual(format_with_suffix(1.5), "1.500")
        self.assertEqual(format_with_suffix(12), "12.00")
        self.assertEqual(format_with_suffix(999.9), "999.9")
        self.assertEqual(format_with_suffix(1000), "1.000K")
        self.assertEqual(format_with_suffix(8256525), "8.257M")
        self.assertEqual(format_with_suffix(4868373980), "4.868G")
        self.assertEqual(format_with_suffix(1234567890123), "1.235T")
        # Rounding up to a boundary moves on to the next suffix / precision.
        self.assertEqual(format_with_suffix(9.9996), "10.00")
        self.assertEqual(format_with_suffix(99.996), "100.0")
        self.assertEqual(format_with_suffix(999.96), "1.000K")

    def test_format_time_s(self):
        self.assertEqual(format_time_s(None), "N/A")
        self.assertEqual(format_time_s(0.0), "0.000ns")
        self.assertEqual(format_time_s(4.25e-8), "42.50ns")
        self.assertEqual(format_time_s(1.5e-4), "150.0us")
        self.assertEqual(format_time_s(0.1147), "114.7ms")
        self.assertEqual(format_time_s(3.071), "3.071s")
        # Rounding up to a boundary moves on to the next unit / precision.
        self.assertEqual(format_time_s(9.99996e-7), "1.000us")
        self.assertEqual(format_time_s(0.99996), "1.000s")
        self.assertEqual(format_time_s(9.9996e-9), "10.00ns")
        self.assertEqual(format_time_s(9.9999e-5), "100.0us")


class TestBenchstatReport(unittest.TestCase):
    # The footnote of the lines that use a median aggregate.
    MEDIAN_FOOTNOTE = (
        "¹ At least one input has only the aggregates of this benchmark: its"
        " median",
        "  aggregate is used (no ±), and there is no U test.",
    )
    # The notice about the benchmarks that lost both memory metrics.
    MEMORY_NOTICE = (
        "allocs/op and peak-mem(B) are not compared for the benchmarks"
        " marked ²:",
        "aggregates have no memory metrics.",
    )

    def _make_run(
        self,
        name,
        rep_idx,
        real_ns,
        cpu_ns,
        allocs=None,
        peak_mem=None,
        counters=None,
    ):
        entry = {
            "name": name,
            "family_index": 0,
            "per_family_instance_index": 0,
            "run_name": name,
            "run_type": "iteration",
            "repetitions": 10,
            "repetition_index": rep_idx,
            "threads": 1,
            "iterations": 1,
            "real_time": real_ns,
            "cpu_time": cpu_ns,
            "time_unit": "ns",
        }
        entry.update(counters or {})
        if allocs is not None or peak_mem is not None:
            entry["memory_iterations"] = 1
        if allocs is not None:
            entry["allocs_per_iter"] = allocs
        if peak_mem is not None:
            entry["max_bytes_used"] = peak_mem
        return entry

    def _make_aggregate(
        self,
        name,
        aggregate_name,
        value,
        unit="time",
        counters=None,
        iterations=None,
    ):
        entry = {
            "name": f"{name}_{aggregate_name}",
            "run_name": name,
            "run_type": "aggregate",
            "aggregate_name": aggregate_name,
            "aggregate_unit": unit,
            "real_time": value,
            "cpu_time": value,
            "time_unit": "ns",
        }
        # The 'iterations' of an aggregate is the number of the repetitions.
        if iterations is not None:
            entry["iterations"] = iterations
        entry.update(counters or {})
        return entry

    def _make_aggregates(
        self, name, mean, median, stddev, counters=None, iterations=None
    ):
        """
        Give the aggregates that are reported by default for the repetitions
        of a benchmark. The counters get the relative spread of the times.
        """
        cv = stddev / mean
        counters = counters or {}
        return [
            self._make_aggregate(
                name, "mean", mean, counters=counters, iterations=iterations
            ),
            self._make_aggregate(
                name, "median", median, counters=counters, iterations=iterations
            ),
            self._make_aggregate(
                name,
                "stddev",
                stddev,
                counters={k: v * cv for k, v in counters.items()},
                iterations=iterations,
            ),
            self._make_aggregate(
                name,
                "cv",
                cv,
                unit="percentage",
                counters=dict.fromkeys(counters, cv),
                iterations=iterations,
            ),
        ]

    def _remove_repetitions(self, json):
        """
        Give the input without the repetitions of every benchmark that has
        aggregates, like --benchmark_report_aggregates_only=true does.
        """
        with_aggregates = {
            b["run_name"]
            for b in json["benchmarks"]
            if b.get("run_type") == "aggregate"
        }
        return {
            "benchmarks": [
                b
                for b in json["benchmarks"]
                if b.get("run_type") == "aggregate"
                or b["run_name"] not in with_aggregates
            ]
        }

    def _load_input(self, filename):
        import json

        test_inputs = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), "Inputs"
        )
        with open(os.path.join(test_inputs, filename)) as f:
            return json.load(f)

    def _table_titles(self, lines):
        return [ln.split()[1] for ln in lines if ln.startswith("name ")]

    def test_multi_metric_tables_and_aggregates_ignored(self):
        json1 = {"benchmarks": []}
        json2 = {"benchmarks": []}
        for i in range(10):
            json1["benchmarks"].append(
                self._make_run(
                    "BM_Kernel",
                    i,
                    real_ns=100_000_000 + i * 100_000,
                    cpu_ns=200_000_000 + i * 100_000,
                    allocs=15_000 + i * 12,
                    peak_mem=1_000_000_000,
                    counters={
                        "INSTRUCTIONS": 500_000_000 + i * 1_000,
                        "CYCLES": 250_000_000 + i * 1_000,
                    },
                )
            )
            json2["benchmarks"].append(
                self._make_run(
                    "BM_Kernel",
                    i,
                    real_ns=100_050_000 + i * 100_000,
                    cpu_ns=150_000_000 + i * 100_000,
                    allocs=30_000 + i * 12,
                    peak_mem=500_000_000,
                    counters={
                        "INSTRUCTIONS": 400_000_000 + i * 1_000,
                        "CYCLES": 200_000_000 + i * 1_000,
                    },
                )
            )
        # Aggregate rows without memory fields must not hide iteration metrics.
        for j in (json1, json2):
            j["benchmarks"].append(
                self._make_aggregate("BM_Kernel", "mean", 100_000_000)
            )

        lines = print_benchstat_report(
            json1, json2, utest=True, utest_alpha=0.05, use_color=False
        )
        joined = "\n".join(lines)
        self.assertEqual(
            self._table_titles(lines),
            [
                "cpu/op",
                "time/op",
                "INSTRUCTIONS",
                "CYCLES",
                "allocs/op",
                "peak-mem(B)",
            ],
        )
        self.assertNotIn("BM_Kernel_mean", joined)
        # Non-significant real_time change renders '~'
        self.assertIn("~ (p=", joined)
        # Significant allocs doubling (+99.64%) and memory halving (-50.00%)
        self.assertIn("15.05K ±", joined)
        self.assertIn("30.05K ±", joined)
        self.assertIn("+99.64%", joined)
        self.assertIn("1.000G ± 0%", joined)
        self.assertIn("500.0M ± 0%", joined)
        self.assertIn("-50.00%", joined)
        # A table with a single line has no geomean line.
        self.assertEqual(joined.count("geomean"), 0)

    def test_optional_tables_omitted_when_absent(self):
        json1 = {
            "benchmarks": [self._make_run("BM_TimeOnly", 0, 1000.0, 2000.0)]
        }
        json2 = {
            "benchmarks": [self._make_run("BM_TimeOnly", 0, 500.0, 1000.0)]
        }
        lines = print_benchstat_report(
            json1, json2, utest=True, use_color=False
        )
        self.assertEqual(self._table_titles(lines), ["cpu/op", "time/op"])
        self.assertIn("-50.00% (n=1)", "\n".join(lines))

    def test_table_per_user_counter_in_both_inputs(self):
        json1 = {
            "benchmarks": [
                self._make_run(
                    "BM_Counters",
                    i,
                    100.0,
                    100.0,
                    counters={"cache-misses": 50 + i, "OnlyInBaseline": 1},
                )
                for i in range(5)
            ]
        }
        json2 = {
            "benchmarks": [
                self._make_run(
                    "BM_Counters",
                    i,
                    100.0,
                    100.0,
                    counters={"OnlyInContender": 1, "cache-misses": 70 + i},
                )
                for i in range(5)
            ]
        }
        lines = print_benchstat_report(json1, json2, use_color=False)
        self.assertEqual(
            self._table_titles(lines), ["cpu/op", "time/op", "cache-misses"]
        )
        self.assertIn("52.00 ± 4%", "\n".join(lines))
        self.assertIn("72.00 ± 3%", "\n".join(lines))

    def test_identical_samples_of_different_sizes(self):
        json1 = {
            "benchmarks": [
                self._make_run("BM_Same", i, 100.0, 100.0) for i in range(3)
            ]
        }
        json2 = {
            "benchmarks": [
                self._make_run("BM_Same", i, 100.0, 100.0) for i in range(4)
            ]
        }

        def count_insignificant():
            lines = print_benchstat_report(json1, json2, use_color=False)
            return "\n".join(lines).count("~ (p=1.000 n=3+4)")

        self.assertEqual(count_insignificant(), 2)
        # Depending on its version, scipy gives a NaN p-value for such samples.
        with unittest.mock.patch(f"{__name__}.mannwhitneyu") as utest_mock:
            utest_mock.return_value.pvalue = float("nan")
            self.assertEqual(count_insignificant(), 2)

    def test_no_repetitions(self):
        json1 = {
            "benchmarks": [
                self._make_run("BM_Fast", 0, 10.0, 9.0),
                self._make_run("BM_Slow", 0, 2_500_000.0, 2_400_000.0),
                self._make_run(
                    "BM_Items", 0, 100.0, 100.0, counters={"items": 1000}
                ),
            ]
        }
        json2 = {
            "benchmarks": [
                self._make_run("BM_Fast", 0, 11.0, 9.9),
                self._make_run("BM_Slow", 0, 2_000_000.0, 1_800_000.0),
                self._make_run(
                    "BM_Items", 0, 100.0, 100.0, counters={"items": 2000}
                ),
            ]
        }
        # A single run has no spread, and the U test cannot be done on it. Two
        # equal values have no sign, and a single line has no geomean line.
        expected = [
            "name       cpu/op   cpu/op  vs base",
            "BM_Fast   9.000ns  9.900ns   +10.00% (n=1)",
            "BM_Slow   2.400ms  1.800ms   -25.00% (n=1)",
            "BM_Items  100.0ns  100.0ns     0.00% (n=1)",
            "geomean   1.293us  1.212us    -6.21%",
            "",
            "name      time/op  time/op  vs base",
            "BM_Fast   10.00ns  11.00ns   +10.00% (n=1)",
            "BM_Slow   2.500ms  2.000ms   -20.00% (n=1)",
            "BM_Items  100.0ns  100.0ns     0.00% (n=1)",
            "geomean   1.357us  1.301us    -4.17%",
            "",
            "name       items   items  vs base",
            "BM_Items  1.000K  2.000K  +100.00% (n=1)",
        ]
        for utest in (True, False):
            with self.subTest(utest=utest):
                self.assertEqual(
                    print_benchstat_report(
                        json1, json2, utest=utest, use_color=False
                    ),
                    expected,
                )

    def test_no_repetitions_input_files(self):
        # Besides the runs, these inputs have the aggregates of a complexity
        # (BigO and RMS), a skipped run, a failed run, and a run whose time
        # unit is not the same in both inputs. The aggregates of a complexity
        # are ignored. The other ones are listed: they cannot be compared.
        lines = print_benchstat_report(
            self._load_input("test1_run1.json"),
            self._load_input("test1_run2.json"),
            use_color=False,
        )
        # The change of BM_100xSlower widens the 'vs base' column.
        self.assertEqual(
            lines,
            [
                "name                    cpu/op   cpu/op  vs base",
                "BM_SameTimes           10.00ns  10.00ns      0.00% (n=1)",
                "BM_2xFaster            50.00ns  25.00ns    -50.00% (n=1)",
                "BM_2xSlower            50.00ns  100.0ns   +100.00% (n=1)",
                "BM_1PercentFaster      100.0ns  99.00ns     -1.00% (n=1)",
                "BM_1PercentSlower      100.0ns  101.0ns     +1.00% (n=1)",
                "BM_10PercentFaster     100.0ns  90.00ns    -10.00% (n=1)",
                "BM_10PercentSlower     100.0ns  110.0ns    +10.00% (n=1)",
                "BM_100xSlower          100.0ns  10.00us  +9900.00% (n=1)",
                "BM_100xFaster          10.00us  100.0ns    -99.00% (n=1)",
                "BM_10PercentCPUToTime  100.0ns  90.00ns    -10.00% (n=1)",
                "BM_ThirdFaster         100.0ns  66.66ns    -33.34% (n=1)",
                "BM_NotBadTimeUnit      500.0ms  600.0ms    +20.00% (n=1)",
                "BM_hasLabel             1.000s   1.000s      0.00% (n=1)",
                "geomean                1.214us  1.183us     -2.57%",
                "",
                "name                   time/op  time/op  vs base",
                "BM_SameTimes           10.00ns  10.00ns      0.00% (n=1)",
                "BM_2xFaster            50.00ns  25.00ns    -50.00% (n=1)",
                "BM_2xSlower            50.00ns  100.0ns   +100.00% (n=1)",
                "BM_1PercentFaster      100.0ns  99.00ns     -1.00% (n=1)",
                "BM_1PercentSlower      100.0ns  101.0ns     +1.00% (n=1)",
                "BM_10PercentFaster     100.0ns  90.00ns    -10.00% (n=1)",
                "BM_10PercentSlower     100.0ns  110.0ns    +10.00% (n=1)",
                "BM_100xSlower          100.0ns  10.00us  +9900.00% (n=1)",
                "BM_100xFaster          10.00us  100.0ns    -99.00% (n=1)",
                "BM_10PercentCPUToTime  100.0ns  110.0ns    +10.00% (n=1)",
                "BM_ThirdFaster         100.0ns  66.67ns    -33.34% (n=1)",
                "BM_NotBadTimeUnit      400.0ms  40.00ms    -90.00% (n=1)",
                "BM_hasLabel             1.000s   1.000s      0.00% (n=1)",
                "geomean                1.194us  975.7ns    -18.27%",
                "",
                "Not compared:",
                "  BM_DifferentTimeUnit (time units differ)",
                "  BM_skipped (skipped or failed)",
                "  BM_error (skipped or failed)",
            ],
        )

    def test_median_aggregates_in_both_inputs(self):
        def make_json(x, y, y_items, y_repetitions):
            return {
                "benchmarks": [
                    *self._make_aggregates(
                        "BM_X", *x, {"items": 1000}, iterations=5
                    ),
                    *self._make_aggregates(
                        "BM_Y", *y, {"items": y_items}, iterations=y_repetitions
                    ),
                ]
            }

        json1 = make_json((100, 98, 2), (2000, 1990, 100), 20, 10)
        json2 = make_json((90, 89, 3), (2200, 2210, 55), 40, 8)
        # The median aggregate of a benchmark stands in for its repetitions,
        # and its 'iterations' is their number. The other aggregates are not
        # used. A median has no spread, and the U test cannot be done on it:
        # the lines are marked, and a footnote under each table says so.
        expected = [
            "name      cpu/op   cpu/op  vs base",
            "BM_X     98.00ns  89.00ns    -9.18% (n=5) ¹",
            "BM_Y     1.990us  2.210us   +11.06% (n=10+8) ¹",
            "geomean  441.6ns  443.5ns    +0.43%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name     time/op  time/op  vs base",
            "BM_X     98.00ns  89.00ns    -9.18% (n=5) ¹",
            "BM_Y     1.990us  2.210us   +11.06% (n=10+8) ¹",
            "geomean  441.6ns  443.5ns    +0.43%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name      items   items  vs base",
            "BM_X     1.000K  1.000K     0.00% (n=5) ¹",
            "BM_Y      20.00   40.00  +100.00% (n=10+8) ¹",
            "geomean   141.4   200.0   +41.42%",
            *self.MEDIAN_FOOTNOTE,
        ]
        for utest in (True, False):
            with self.subTest(utest=utest):
                self.assertEqual(
                    print_benchstat_report(
                        json1, json2, utest=utest, use_color=False
                    ),
                    expected,
                )

    def test_median_aggregate_in_one_input(self):
        # BM_X only has the aggregates. No repetition of BM_Failed can be
        # used, so its median aggregate is used.
        aggregates = {
            "benchmarks": [
                *self._make_aggregates("BM_X", 100, 98, 2, iterations=5),
                dict(self._make_run("BM_Failed", 0, 0.0, 0.0), skipped=True),
                dict(
                    self._make_run("BM_Failed", 1, 0.0, 0.0),
                    error_occurred=True,
                ),
                *self._make_aggregates("BM_Failed", 51, 50, 1, iterations=3),
            ]
        }
        # The aggregates of BM_X are unlike its repetitions: they would stand
        # out in the report, if they were used.
        repetitions = {
            "benchmarks": [
                *(
                    self._make_run("BM_X", i, 70.0 + i, 70.0 + i)
                    for i in range(4)
                ),
                *self._make_aggregates("BM_X", 1e9, 1e9, 1e9, iterations=4),
                *(
                    self._make_run("BM_Failed", i, 40.0 + i, 40.0 + i)
                    for i in range(3)
                ),
            ]
        }
        # Only the side with the repetitions has a spread, and there is no U
        # test.
        expected = [
            "name             cpu/op        cpu/op  vs base",
            "BM_X            98.00ns  71.50ns ± 2%   -27.04% (n=5+4) ¹",
            "BM_Failed       50.00ns  41.00ns ± 2%   -18.00% (n=3) ¹",
            "geomean         70.00ns       54.14ns   -22.65%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name            time/op       time/op  vs base",
            "BM_X            98.00ns  71.50ns ± 2%   -27.04% (n=5+4) ¹",
            "BM_Failed       50.00ns  41.00ns ± 2%   -18.00% (n=3) ¹",
            "geomean         70.00ns       54.14ns   -22.65%",
            *self.MEDIAN_FOOTNOTE,
        ]
        expected_reversed = [
            "name             cpu/op        cpu/op  vs base",
            "BM_X       71.50ns ± 2%       98.00ns   +37.06% (n=4+5) ¹",
            "BM_Failed  41.00ns ± 2%       50.00ns   +21.95% (n=3) ¹",
            "geomean         54.14ns       70.00ns   +29.29%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name            time/op       time/op  vs base",
            "BM_X       71.50ns ± 2%       98.00ns   +37.06% (n=4+5) ¹",
            "BM_Failed  41.00ns ± 2%       50.00ns   +21.95% (n=3) ¹",
            "geomean         54.14ns       70.00ns   +29.29%",
            *self.MEDIAN_FOOTNOTE,
        ]
        for utest in (True, False):
            with self.subTest(utest=utest):
                self.assertEqual(
                    print_benchstat_report(
                        aggregates, repetitions, utest=utest, use_color=False
                    ),
                    expected,
                )
                self.assertEqual(
                    print_benchstat_report(
                        repetitions, aggregates, utest=utest, use_color=False
                    ),
                    expected_reversed,
                )

    def test_repetitions_and_aggregates_mixed_in_one_input(self):
        def make_json(rep_ns, median_ns):
            return {
                "benchmarks": [
                    *(
                        self._make_run("BM_Rep", i, rep_ns + i, rep_ns + i)
                        for i in range(5)
                    ),
                    *self._make_aggregates(
                        "BM_Rep", 1e9, 1e9, 1e9, iterations=5
                    ),
                    *self._make_aggregates(
                        "BM_Agg", median_ns, median_ns, 1, iterations=5
                    ),
                ]
            }

        # Each benchmark is compared by the best data that the inputs have
        # for it: the repetitions of BM_Rep, and the median aggregate of
        # BM_Agg. The geomean line covers both.
        expected = [
            "name           cpu/op        cpu/op  vs base",
            "BM_Rep   102.0ns ± 2%  112.0ns ± 2%    +9.80% (p=0.008 n=5)",
            "BM_Agg        200.0ns       150.0ns   -25.00% (n=5) ¹",
            "geomean       142.8ns       129.6ns    -9.25%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name          time/op       time/op  vs base",
            "BM_Rep   102.0ns ± 2%  112.0ns ± 2%    +9.80% (p=0.008 n=5)",
            "BM_Agg        200.0ns       150.0ns   -25.00% (n=5) ¹",
            "geomean       142.8ns       129.6ns    -9.25%",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(
                make_json(100.0, 200), make_json(110.0, 150), use_color=False
            ),
            expected,
        )

    def test_other_aggregates_are_not_lines(self):
        def make_json(rep_ns, median_ns):
            benchmarks = [self._make_run("BM_Rep", 0, rep_ns, rep_ns)]
            for name, value in (("BM_Rep", 1e9), ("BM_Agg", median_ns)):
                benchmarks += self._make_aggregates(
                    name, 1e9, value, 1e9, iterations=4
                )
                # User-defined statistics: a time, a percentage, and one with
                # an empty name.
                benchmarks += [
                    self._make_aggregate(name, "max", 1e9, iterations=4),
                    self._make_aggregate(
                        name, "mad", 0.5, unit="percentage", iterations=4
                    ),
                    self._make_aggregate(name, "", 1e9, iterations=4),
                ]
            return {"benchmarks": benchmarks}

        # BM_Rep has a repetition, so none of its aggregates is used. Only
        # the median aggregate of BM_Agg is used. No notice is about the
        # other aggregates.
        expected = [
            "name      cpu/op   cpu/op  vs base",
            "BM_Rep   100.0ns  110.0ns   +10.00% (n=1)",
            "BM_Agg   200.0ns  150.0ns   -25.00% (n=4) ¹",
            "geomean  141.4ns  128.5ns    -9.17%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name     time/op  time/op  vs base",
            "BM_Rep   100.0ns  110.0ns   +10.00% (n=1)",
            "BM_Agg   200.0ns  150.0ns   -25.00% (n=4) ¹",
            "geomean  141.4ns  128.5ns    -9.17%",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(
                make_json(100.0, 200), make_json(110.0, 150), use_color=False
            ),
            expected,
        )

    def test_unrecognised_aggregates_not_compared(self):
        def make_json(value):
            def make(name, **kwargs):
                return self._make_aggregate(name, "median", value, **kwargs)

            # An aggregate that does not say which one it is, like those of
            # old versions of the library. Its name is not enough.
            unnamed = make("BM_NoName", iterations=5)
            del unnamed["aggregate_name"]
            return {
                "benchmarks": [
                    make("BM_Good", iterations=5),
                    unnamed,
                    # Not a usable number of repetitions.
                    make("BM_Missing"),
                    make("BM_Zero", iterations=0),
                    make("BM_Bool", iterations=True),
                    make("BM_Float", iterations=5.0),
                    make("BM_String", iterations="5"),
                    # Not the median of the times.
                    make("BM_Percentage", unit="percentage", iterations=5),
                    dict(make("BM_Skipped", iterations=5), skipped=True),
                ]
            }

        expected = [
            "name      cpu/op   cpu/op  vs base",
            "BM_Good  100.0ns  110.0ns   +10.00% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name     time/op  time/op  vs base",
            "BM_Good  100.0ns  110.0ns   +10.00% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
            "",
            "Not compared:",
            "  BM_NoName_median (no median aggregate)",
            "  BM_Missing (no median aggregate)",
            "  BM_Zero (no median aggregate)",
            "  BM_Bool (no median aggregate)",
            "  BM_Float (no median aggregate)",
            "  BM_String (no median aggregate)",
            "  BM_Percentage (no median aggregate)",
            "  BM_Skipped (no median aggregate)",
        ]
        self.assertEqual(
            print_benchstat_report(
                make_json(100), make_json(110), use_color=False
            ),
            expected,
        )

    def test_duplicate_median_aggregates(self):
        json1 = {
            "benchmarks": [
                self._make_aggregate("BM_X", "median", 100, iterations=5),
                self._make_aggregate("BM_X", "median", 900, iterations=9),
            ]
        }
        json2 = {
            "benchmarks": [
                # This one cannot be used: it has no 'iterations'.
                self._make_aggregate("BM_X", "median", 990),
                self._make_aggregate("BM_X", "median", 110, iterations=5),
                self._make_aggregate("BM_X", "median", 120, iterations=7),
            ]
        }
        # The first median aggregate that can be used is the one.
        expected = [
            "name      cpu/op   cpu/op  vs base",
            "BM_X     100.0ns  110.0ns   +10.00% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name     time/op  time/op  vs base",
            "BM_X     100.0ns  110.0ns   +10.00% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )

    def test_benchmark_named_like_an_aggregate(self):
        def make_json(run_ns, median_ns):
            return {
                "benchmarks": [
                    # A run of the benchmark BM_foo_median.
                    self._make_run("BM_foo_median", 0, run_ns, run_ns),
                    # The aggregates of the benchmark BM_foo: the name of
                    # its median aggregate is BM_foo_median, too.
                    *self._make_aggregates(
                        "BM_foo", median_ns, median_ns, 1, iterations=3
                    ),
                ]
            }

        expected = [
            "name            cpu/op   cpu/op  vs base",
            "BM_foo_median  100.0ns  110.0ns   +10.00% (n=1)",
            "BM_foo         200.0ns  150.0ns   -25.00% (n=3) ¹",
            "geomean        141.4ns  128.5ns    -9.17%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name           time/op  time/op  vs base",
            "BM_foo_median  100.0ns  110.0ns   +10.00% (n=1)",
            "BM_foo         200.0ns  150.0ns   -25.00% (n=3) ¹",
            "geomean        141.4ns  128.5ns    -9.17%",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(
                make_json(100.0, 200), make_json(110.0, 150), use_color=False
            ),
            expected,
        )

    def test_median_aggregate_after_filter(self):
        json = {
            "benchmarks": [
                *(
                    self._make_run("BM_Old", i, 100.0 + i, 100.0 + i)
                    for i in range(5)
                ),
                *self._make_aggregates("BM_Old", 1e9, 1e9, 1e9, iterations=5),
                *self._make_aggregates("BM_New", 151, 150, 1, iterations=5),
            ]
        }
        # In its 'filters' mode, compare.py gives the two families a common
        # name. The name of an aggregate keeps its ending.
        replacement = "[BM_Old vs. BM_New]"
        json1 = filter_benchmark(json, "BM_Old", replacement)
        json2 = filter_benchmark(json, "BM_New", replacement)
        expected = [
            "name                       cpu/op        cpu/op  vs base",
            "[BM_Old vs. BM_New]  102.0ns ± 2%       150.0ns   +47.06% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name                      time/op       time/op  vs base",
            "[BM_Old vs. BM_New]  102.0ns ± 2%       150.0ns   +47.06% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )

    def test_aggregates_only_custom_statistic_input_files(self):
        # The only aggregate of these inputs is a custom statistic: there is
        # no median aggregate to compare.
        lines = print_benchstat_report(
            self._load_input("test4_run0.json"),
            self._load_input("test4_run1.json"),
            use_color=False,
        )
        self.assertEqual(
            lines,
            [
                "No benchmarks to compare.",
                "",
                "Not compared:",
                "  whocares (no median aggregate)",
            ],
        )

    def test_aggregates_only_complexity_aggregates_ignored(self):
        aggregates = self._make_aggregates("BM_X", 100, 98, 2, iterations=5)
        # The aggregates of a complexity have no time to compare.
        complexity = [
            {
                "name": "BM_X_BigO",
                "run_name": "BM_X",
                "run_type": "aggregate",
                "aggregate_name": "BigO",
                "cpu_coefficient": 4.2,
                "real_coefficient": 6.4,
                "big_o": "N",
                "time_unit": "ns",
            },
            {
                "name": "BM_X_RMS",
                "run_name": "BM_X",
                "run_type": "aggregate",
                "aggregate_name": "RMS",
                "rms": 0.0045,
            },
        ]
        json1 = {"benchmarks": aggregates}
        json2 = {"benchmarks": aggregates + complexity}
        lines = print_benchstat_report(json2, json2, use_color=False)
        # They are ignored: they have no line, and no notice is about them.
        self.assertEqual(
            lines,
            [
                "name      cpu/op   cpu/op  vs base",
                "BM_X     98.00ns  98.00ns     0.00% (n=5) ¹",
                *self.MEDIAN_FOOTNOTE,
                "",
                "name     time/op  time/op  vs base",
                "BM_X     98.00ns  98.00ns     0.00% (n=5) ¹",
                *self.MEDIAN_FOOTNOTE,
            ],
        )
        self.assertEqual(
            lines, print_benchstat_report(json1, json1, use_color=False)
        )

    def test_repetitions_with_aggregates(self):
        def make_json(real_ns, cpu_ns, items, with_aggregates=True):
            benchmarks = []
            for name, scale in (("BM_X", 1), ("BM_Y", 10)):
                benchmarks += [
                    self._make_run(
                        name,
                        i,
                        scale * (real_ns + i),
                        scale * (cpu_ns + i),
                        counters={"items": items + i},
                    )
                    for i in range(5)
                ]
                if with_aggregates:
                    # The aggregates are unlike the repetitions: they would
                    # stand out in the report, if they were used.
                    benchmarks += self._make_aggregates(
                        name, 1e9, 1e9, 1e9, {"items": 1e9}
                    )
            return {"benchmarks": benchmarks}

        json1 = make_json(100.0, 90.0, 100)
        json2 = make_json(120.0, 99.0, 200)
        expected = [
            "name           cpu/op        cpu/op  vs base",
            "BM_X     92.00ns ± 2%  101.0ns ± 2%    +9.78% (p=0.008 n=5)",
            "BM_Y     920.0ns ± 2%  1.010us ± 2%    +9.78% (p=0.008 n=5)",
            "geomean       290.9ns       319.4ns    +9.78%",
            "",
            "name          time/op       time/op  vs base",
            "BM_X     102.0ns ± 2%  122.0ns ± 2%   +19.61% (p=0.008 n=5)",
            "BM_Y     1.020us ± 2%  1.220us ± 2%   +19.61% (p=0.008 n=5)",
            "geomean       322.6ns       385.8ns   +19.61%",
            "",
            "name          items       items  vs base",
            "BM_X     102.0 ± 2%  202.0 ± 1%   +98.04% (p=0.008 n=5)",
            "BM_Y     102.0 ± 2%  202.0 ± 1%   +98.04% (p=0.008 n=5)",
            "geomean       102.0       202.0   +98.04%",
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )
        self.assertEqual(
            print_benchstat_report(json1, json2, utest=False, use_color=False),
            [ln.replace("(p=0.008 n=5)", "(n=5)") for ln in expected],
        )
        # The report is the same without the aggregates, in either input.
        json1_plain = make_json(100.0, 90.0, 100, with_aggregates=False)
        json2_plain = make_json(120.0, 99.0, 200, with_aggregates=False)
        for lhs, rhs in (
            (json1_plain, json2_plain),
            (json1, json2_plain),
            (json1_plain, json2),
        ):
            self.assertEqual(
                print_benchstat_report(lhs, rhs, use_color=False), expected
            )

    def test_no_repetitions_vs_repetitions_with_aggregates(self):
        single = {"benchmarks": [self._make_run("BM_X", 0, 100.0, 100.0)]}
        repeated = {
            "benchmarks": [
                *(
                    self._make_run("BM_X", i, 80.0 + i, 80.0 + i)
                    for i in range(5)
                ),
                *self._make_aggregates("BM_X", 1e9, 1e9, 1e9),
            ]
        }
        # The single run has no spread, and rules the U test out. There is
        # one benchmark, so there is no geomean line.
        self.assertEqual(
            print_benchstat_report(single, repeated, use_color=False),
            [
                "name           cpu/op        cpu/op  vs base",
                "BM_X          100.0ns  82.00ns ± 2%   -18.00% (n=1+5)",
                "",
                "name          time/op       time/op  vs base",
                "BM_X          100.0ns  82.00ns ± 2%   -18.00% (n=1+5)",
            ],
        )
        self.assertEqual(
            print_benchstat_report(repeated, single, use_color=False),
            [
                "name           cpu/op        cpu/op  vs base",
                "BM_X     82.00ns ± 2%       100.0ns   +21.95% (n=5+1)",
                "",
                "name          time/op       time/op  vs base",
                "BM_X     82.00ns ± 2%       100.0ns   +21.95% (n=5+1)",
            ],
        )

    def test_change_from_zero(self):
        def make_json(cpu, real, items):
            return {
                "benchmarks": [
                    self._make_run(
                        "BM_X", i, real[i], cpu[i], counters={"items": items[i]}
                    )
                    for i in range(len(cpu))
                ]
            }

        # The change from zero is unknown, whatever the new value is. Zero
        # is equal to zero, and the change to zero is a change like any
        # other.
        self.assertEqual(
            print_benchstat_report(
                make_json(cpu=[0], real=[0], items=[3]),
                make_json(cpu=[3], real=[0], items=[0]),
                use_color=False,
            ),
            [
                "name      cpu/op   cpu/op  vs base",
                "BM_X     0.000ns  3.000ns         ? (n=1)",
                "",
                "name     time/op  time/op  vs base",
                "BM_X     0.000ns  0.000ns     0.00% (n=1)",
                "",
                "name     items  items  vs base",
                "BM_X     3.000  0.000  -100.00% (n=1)",
            ],
        )

        # The result of the U test is shown as usual.
        json1 = make_json(
            cpu=[0, 0, 0, 0], real=[1, 2, 3, 4], items=[0, 0, 0, 0]
        )
        json2 = make_json(
            cpu=[1, 2, 3, 4], real=[0, 0, 0, 0], items=[0, 0, 0, 0]
        )
        expected = [
            "name            cpu/op         cpu/op  vs base",
            "BM_X      0.000ns ± 0%  2.500ns ± 60%         ? (p=0.021 n=4)",
            "",
            "name           time/op        time/op  vs base",
            "BM_X     2.500ns ± 60%   0.000ns ± 0%  -100.00% (p=0.021 n=4)",
            "",
            "name          items       items  vs base",
            "BM_X     0.000 ± 0%  0.000 ± 0%         ~ (p=1.000 n=4)",
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )
        expected = [
            "name            cpu/op         cpu/op  vs base",
            "BM_X      0.000ns ± 0%  2.500ns ± 60%         ? (n=4)",
            "",
            "name           time/op        time/op  vs base",
            "BM_X     2.500ns ± 60%   0.000ns ± 0%  -100.00% (n=4)",
            "",
            "name          items       items  vs base",
            "BM_X     0.000 ± 0%  0.000 ± 0%     0.00% (n=4)",
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, utest=False, use_color=False),
            expected,
        )

        # With one repetition less, the U test finds no change: this is
        # shown instead of the unknown change from zero.
        expected = [
            "name            cpu/op         cpu/op  vs base",
            "BM_X      0.000ns ± 0%  2.000ns ± 50%         ~ (p=0.064 n=3)",
            "",
            "name           time/op        time/op  vs base",
            "BM_X     2.000ns ± 50%   0.000ns ± 0%         ~ (p=0.064 n=3)",
            "",
            "name          items       items  vs base",
            "BM_X     0.000 ± 0%  0.000 ± 0%         ~ (p=1.000 n=3)",
        ]
        self.assertEqual(
            print_benchstat_report(
                make_json(cpu=[0, 0, 0], real=[1, 2, 3], items=[0, 0, 0]),
                make_json(cpu=[1, 2, 3], real=[0, 0, 0], items=[0, 0, 0]),
                use_color=False,
            ),
            expected,
        )

    def test_equal_values(self):
        def make_json(tail):
            return {
                "benchmarks": [
                    self._make_run("BM_Same", 0, 100.0, 100.0),
                    *(
                        self._make_run("BM_Tail", i, t, t)
                        for i, t in enumerate(tail)
                    ),
                ]
            }

        # The U test tells the two samples of BM_Tail apart, but their
        # medians are equal. Two equal values have no sign, unlike the
        # change of the geomean line.
        json1 = make_json([1, 2, 3, 5, 5, 5, 5])
        json2 = make_json([5, 5, 5, 5, 7, 8, 9])
        expected = [
            "name            cpu/op         cpu/op  vs base",
            "BM_Same        100.0ns        100.0ns     0.00% (n=1)",
            "BM_Tail  5.000ns ± 80%  5.000ns ± 80%     0.00% (p=0.024 n=7)",
            "geomean        22.36ns        22.36ns    +0.00%",
            "",
            "name           time/op        time/op  vs base",
            "BM_Same        100.0ns        100.0ns     0.00% (n=1)",
            "BM_Tail  5.000ns ± 80%  5.000ns ± 80%     0.00% (p=0.024 n=7)",
            "geomean        22.36ns        22.36ns    +0.00%",
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )
        self.assertEqual(
            print_benchstat_report(json1, json2, utest=False, use_color=False),
            [ln.replace("(p=0.024 n=7)", "(n=7)") for ln in expected],
        )

    def test_p_value_equal_to_alpha(self):
        json1, json2 = (
            {
                "benchmarks": [
                    self._make_run("BM_X", i, t, t) for i, t in enumerate(times)
                ]
            }
            for times in ((90.0, 110.0), (100.0, 120.0))
        )

        def report(pvalue):
            with unittest.mock.patch(f"{__name__}.mannwhitneyu") as utest_mock:
                utest_mock.return_value.pvalue = pvalue
                return print_benchstat_report(
                    json1, json2, utest_alpha=0.05, use_color=False
                )

        # A p-value equal to the significance level is significant: the
        # change is shown.
        self.assertEqual(
            report(0.05),
            [
                "name            cpu/op         cpu/op  vs base",
                "BM_X     100.0ns ± 10%   110.0ns ± 9%   +10.00% (p=0.050 n=2)",
                "",
                "name           time/op        time/op  vs base",
                "BM_X     100.0ns ± 10%   110.0ns ± 9%   +10.00% (p=0.050 n=2)",
            ],
        )
        # The next p-value above it is not.
        self.assertEqual(
            report(math.nextafter(0.05, 1.0)),
            [
                "name            cpu/op         cpu/op  vs base",
                "BM_X     100.0ns ± 10%   110.0ns ± 9%         ~ (p=0.050 n=2)",
                "",
                "name           time/op        time/op  vs base",
                "BM_X     100.0ns ± 10%   110.0ns ± 9%         ~ (p=0.050 n=2)",
            ],
        )

    def test_non_finite_values(self):
        values = {
            "BM_NaN": float("nan"),
            "BM_Inf": float("inf"),
            "BM_NegInf": -float("inf"),
        }
        # The baseline has such a value as the CPU time and as the counter x,
        # the contender has it as the real time and as the counter y.
        json1 = {
            "benchmarks": [
                self._make_run(name, 0, 3.0, v, counters={"x": v, "y": 3})
                for name, v in values.items()
            ]
        }
        json2 = {
            "benchmarks": [
                self._make_run(name, 0, v, 3.0, counters={"x": 3, "y": v})
                for name, v in values.items()
            ]
        }
        # A NaN is not equal to itself: the inputs are compared as text.
        inputs = repr((json1, json2))
        # Such a value is read as zero, and treated like any other zero.
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False),
            [
                "name        cpu/op   cpu/op  vs base",
                "BM_NaN     0.000ns  3.000ns         ? (n=1)",
                "BM_Inf     0.000ns  3.000ns         ? (n=1)",
                "BM_NegInf  0.000ns  3.000ns         ? (n=1)",
                "geomean          ¹  3.000ns         ?",
                "¹ values must be >0 to compute geomean",
                "",
                "name       time/op  time/op  vs base",
                "BM_NaN     3.000ns  0.000ns  -100.00% (n=1)",
                "BM_Inf     3.000ns  0.000ns  -100.00% (n=1)",
                "BM_NegInf  3.000ns  0.000ns  -100.00% (n=1)",
                "geomean    3.000ns                  ? ¹ ²",
                "¹ values must be >0 to compute geomean",
                "² new / old must be >0 to compute geomean",
                "",
                "name           x      x  vs base",
                "BM_NaN     0.000  3.000         ? (n=1)",
                "BM_Inf     0.000  3.000         ? (n=1)",
                "BM_NegInf  0.000  3.000         ? (n=1)",
                "geomean        ¹  3.000         ?",
                "¹ values must be >0 to compute geomean",
                "",
                "name           y      y  vs base",
                "BM_NaN     3.000  0.000  -100.00% (n=1)",
                "BM_Inf     3.000  0.000  -100.00% (n=1)",
                "BM_NegInf  3.000  0.000  -100.00% (n=1)",
                "geomean    3.000                ? ¹ ²",
                "¹ values must be >0 to compute geomean",
                "² new / old must be >0 to compute geomean",
            ],
        )
        self.assertEqual(repr((json1, json2)), inputs)

    def test_geomean_line(self):
        def make_json(a, b):
            counters = ("to_zero", "zero_to_zero", "from_and_to_zero")
            return {
                "benchmarks": [
                    self._make_run(
                        name,
                        0,
                        real,
                        cpu,
                        counters=dict(zip(counters, values, strict=True)),
                    )
                    for name, (cpu, real, *values) in (("BM_A", a), ("BM_B", b))
                ]
            }

        # The values of a benchmark are its CPU time, its real time, and its
        # counters. Each table is a case of its own.
        json1 = make_json(a=(1, 0, 3, 0, 0), b=(4, 2, 2, 2, 2))
        json2 = make_json(a=(4, 3, 0, 0, 3), b=(4, 4, 4, 8, 0))
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False),
            [
                # All the values are above zero.
                "name      cpu/op   cpu/op  vs base",
                "BM_A     1.000ns  4.000ns  +300.00% (n=1)",
                "BM_B     4.000ns  4.000ns     0.00% (n=1)",
                "geomean  2.000ns  4.000ns  +100.00%",
                "",
                # A zero in the baseline: the mark stands for its geomean,
                # and the change from zero is unknown, with no footnote.
                "name     time/op  time/op  vs base",
                "BM_A     0.000ns  3.000ns         ? (n=1)",
                "BM_B     2.000ns  4.000ns  +100.00% (n=1)",
                "geomean        ¹  3.464ns         ?",
                "¹ values must be >0 to compute geomean",
                "",
                # A zero in the contender: both marks follow the change.
                "name     to_zero  to_zero  vs base",
                "BM_A       3.000    0.000  -100.00% (n=1)",
                "BM_B       2.000    4.000  +100.00% (n=1)",
                "geomean    2.449                  ? ¹ ²",
                "¹ values must be >0 to compute geomean",
                "² new / old must be >0 to compute geomean",
                "",
                # Two zeroes in a line: no change, so the ratios are 1 and 4.
                "name     zero_to_zero  zero_to_zero  vs base",
                "BM_A            0.000         0.000     0.00% (n=1)",
                "BM_B            2.000         8.000  +300.00% (n=1)",
                "geomean             ¹                +100.00% ¹",
                "¹ values must be >0 to compute geomean",
                "",
                # A line from zero and a line to zero: the former decides.
                "name     from_and_to_zero  from_and_to_zero  vs base",
                "BM_A                0.000             3.000         ? (n=1)",
                "BM_B                2.000             0.000  -100.00% (n=1)",
                "geomean                 ¹                           ? ¹",
                "¹ values must be >0 to compute geomean",
            ],
        )

    def test_wide_change_keeps_alignment(self):
        def make_json(a, b):
            return {
                "benchmarks": [
                    self._make_run(name, i, real, cpu)
                    for name, runs in (("BM_A", a), ("BM_B", b))
                    for i, (cpu, real) in enumerate(runs)
                ]
            }

        # The change of the CPU time of BM_A has four digits: the column is
        # wider for every line of this table, and of this table only.
        self.assertEqual(
            print_benchstat_report(
                make_json(a=[(100, 100)], b=[(100, 100)]),
                make_json(a=[(10000, 110)], b=[(110, 110)]),
                use_color=False,
            ),
            [
                "name      cpu/op   cpu/op  vs base",
                "BM_A     100.0ns  10.00us  +9900.00% (n=1)",
                "BM_B     100.0ns  110.0ns    +10.00% (n=1)",
                "geomean  100.0ns  1.049us   +948.81%",
                "",
                "name     time/op  time/op  vs base",
                "BM_A     100.0ns  110.0ns   +10.00% (n=1)",
                "BM_B     100.0ns  110.0ns   +10.00% (n=1)",
                "geomean  100.0ns  110.0ns   +10.00%",
            ],
        )

        # The geomean line widens the column, too.
        expected = [
            "name           cpu/op        cpu/op  vs base",
            "BM_A     100.0ns ± 1%  10.00us ± 0%          ~ (p=0.333 n=2)",
            "BM_B     1.000us ± 1%  100.0us ± 0%          ~ (p=0.333 n=2)",
            "geomean       316.2ns       31.62us  +9900.00%",
            "",
            "name          time/op       time/op  vs base",
            "BM_A     100.0ns ± 1%  10.00us ± 0%          ~ (p=0.333 n=2)",
            "BM_B     1.000us ± 1%  100.0us ± 0%          ~ (p=0.333 n=2)",
            "geomean       316.2ns       31.62us  +9900.00%",
        ]
        self.assertEqual(
            print_benchstat_report(
                make_json(
                    a=[(99, 99), (101, 101)], b=[(990, 990), (1010, 1010)]
                ),
                make_json(
                    a=[(9999, 9999), (10001, 10001)],
                    b=[(99990, 99990), (100010, 100010)],
                ),
                use_color=False,
            ),
            expected,
        )

    def test_not_compared(self):
        def run(name, ns, **fields):
            return dict(self._make_run(name, 0, ns, ns), **fields)

        def mean(name):
            return self._make_aggregate(name, "mean", 100.0, iterations=5)

        # The contender has the benchmarks in another order.
        json1 = {
            "benchmarks": [
                run("BM_Compared", 100.0),
                run("BM_Units", 100.0),
                run("BM_Skipped", 0.0, skipped=True),
                mean("BM_NoMedian"),
                mean("BM_TwoReasons"),
                run("BM_NewFailed", 100.0),
                run("BM_OnlyOld", 0.0, error_occurred=True),
            ]
        }
        json2 = {
            "benchmarks": [
                run("BM_OnlyNew", 100.0),
                run("BM_NewFailed", 0.0, error_occurred=True),
                run("BM_TwoReasons", 0.0, skipped=True),
                run("BM_NoMedian", 100.0),
                run("BM_Skipped", 100.0),
                run("BM_Units", 100.0, time_unit="us"),
                run("BM_Compared", 110.0),
            ]
        }
        # The benchmarks that both inputs have are listed in the order of
        # the baseline, with its reason if both inputs have one. A benchmark
        # that only one input has is left out without a word.
        tables = [
            "name          cpu/op   cpu/op  vs base",
            "BM_Compared  100.0ns  110.0ns   +10.00% (n=1)",
            "",
            "name         time/op  time/op  vs base",
            "BM_Compared  100.0ns  110.0ns   +10.00% (n=1)",
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False),
            [
                *tables,
                "",
                "Not compared:",
                "  BM_Units (time units differ)",
                "  BM_Skipped (skipped or failed)",
                "  BM_NoMedian (no median aggregate)",
                "  BM_TwoReasons (no median aggregate)",
                "  BM_NewFailed (skipped or failed)",
            ],
        )

        # There is no list, if nothing is left out.
        json1 = {
            "benchmarks": [
                run("BM_Compared", 100.0),
                run("BM_OnlyOld", 0.0, error_occurred=True),
            ]
        }
        json2 = {
            "benchmarks": [
                run("BM_OnlyNew", 100.0),
                run("BM_Compared", 110.0),
            ]
        }
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), tables
        )

    def test_no_benchmarks_to_compare(self):
        def make_json(name, time_unit="ns"):
            run = self._make_run(name, 0, 100.0, 100.0)
            return {"benchmarks": [dict(run, time_unit=time_unit)]}

        empty = {"benchmarks": []}
        # The inputs have no benchmark in common, or no benchmark at all.
        for json1, json2 in (
            (make_json("BM_A"), make_json("BM_B")),
            (make_json("BM_A"), empty),
            (empty, empty),
        ):
            self.assertEqual(
                print_benchstat_report(json1, json2, use_color=False),
                ["No benchmarks to compare."],
            )
        # They have a benchmark in common, which cannot be compared.
        self.assertEqual(
            print_benchstat_report(
                make_json("BM_A"), make_json("BM_A", "us"), use_color=False
            ),
            [
                "No benchmarks to compare.",
                "",
                "Not compared:",
                "  BM_A (time units differ)",
            ],
        )
        # The line is absent, if a benchmark is compared.
        self.assertEqual(
            print_benchstat_report(
                make_json("BM_A"), make_json("BM_A"), use_color=False
            ),
            [
                "name      cpu/op   cpu/op  vs base",
                "BM_A     100.0ns  100.0ns     0.00% (n=1)",
                "",
                "name     time/op  time/op  vs base",
                "BM_A     100.0ns  100.0ns     0.00% (n=1)",
            ],
        )

    def test_repetitions_with_another_time_unit(self):
        def make_runs(name, ns, with_us_run):
            runs = [self._make_run(name, i, ns + i, ns + i) for i in range(5)]
            if with_us_run:
                # One more repetition, in another time unit.
                run = self._make_run(name, 5, 7.0, 7.0)
                runs.append(dict(run, time_unit="us"))
            return runs

        json1 = {
            "benchmarks": [
                *make_runs("BM_OldMixed", 100.0, True),
                *make_runs("BM_NewMixed", 200.0, False),
            ]
        }
        json2 = {
            "benchmarks": [
                *make_runs("BM_OldMixed", 110.0, False),
                *make_runs("BM_NewMixed", 220.0, True),
            ]
        }
        # Only the repetitions in the time unit of the first entry of the
        # baseline are compared: n is 5, although an input has 6 of them.
        expected = [
            "name               cpu/op        cpu/op  vs base",
            "BM_OldMixed  102.0ns ± 2%  112.0ns ± 2%    +9.80% (p=0.008 n=5)",
            "BM_NewMixed  202.0ns ± 1%  222.0ns ± 1%    +9.90% (p=0.008 n=5)",
            "geomean           143.5ns       157.7ns    +9.85%",
            "",
            "name              time/op       time/op  vs base",
            "BM_OldMixed  102.0ns ± 2%  112.0ns ± 2%    +9.80% (p=0.008 n=5)",
            "BM_NewMixed  202.0ns ± 1%  222.0ns ± 1%    +9.90% (p=0.008 n=5)",
            "geomean           143.5ns       157.7ns    +9.85%",
            "",
            "Some repetitions were left out, because their time unit differs:",
            "  BM_OldMixed",
            "  BM_NewMixed",
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )

    def test_memory_notice(self):
        def repetitions(name, ns, allocs=None, peak_mem=None):
            return [
                self._make_run(name, i, ns + i, ns + i, allocs, peak_mem)
                for i in range(5)
            ]

        def aggregates(name, ns):
            return self._make_aggregates(name, ns, ns, 1, iterations=5)

        def report(baseline, contender):
            return print_benchstat_report(
                {"benchmarks": baseline},
                {"benchmarks": contender},
                use_color=False,
            )

        # Only the repetitions of BM_Lost have memory metrics. They cannot be
        # compared with its median aggregate, which has none: its lines have
        # a second mark, which the notice refers to. BM_Other never had any
        # memory metric to compare.
        with_repetitions = [
            *repetitions("BM_Lost", 200.0, allocs=5, peak_mem=500),
            *repetitions("BM_Other", 100.0),
        ]
        with_aggregates = [
            *aggregates("BM_Lost", 150),
            *aggregates("BM_Other", 110),
        ]
        expected = [
            "name            cpu/op        cpu/op  vs base",
            "BM_Lost   202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            "BM_Other  102.0ns ± 2%       110.0ns    +7.84% (n=5) ¹",
            "geomean        143.5ns       128.5ns   -10.51%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name           time/op       time/op  vs base",
            "BM_Lost   202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            "BM_Other  102.0ns ± 2%       110.0ns    +7.84% (n=5) ¹",
            "geomean        143.5ns       128.5ns   -10.51%",
            *self.MEDIAN_FOOTNOTE,
            "",
            *self.MEMORY_NOTICE,
        ]
        self.assertEqual(report(with_repetitions, with_aggregates), expected)
        expected = [
            "name            cpu/op        cpu/op  vs base",
            "BM_Lost        150.0ns  202.0ns ± 1%   +34.67% (n=5) ¹ ²",
            "BM_Other       110.0ns  102.0ns ± 2%    -7.27% (n=5) ¹",
            "geomean        128.5ns       143.5ns   +11.75%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name           time/op       time/op  vs base",
            "BM_Lost        150.0ns  202.0ns ± 1%   +34.67% (n=5) ¹ ²",
            "BM_Other       110.0ns  102.0ns ± 2%    -7.27% (n=5) ¹",
            "geomean        128.5ns       143.5ns   +11.75%",
            *self.MEDIAN_FOOTNOTE,
            "",
            *self.MEMORY_NOTICE,
        ]
        self.assertEqual(report(with_aggregates, with_repetitions), expected)

        # The notice names every metric that a benchmark lost.
        expected = [
            "name             cpu/op        cpu/op  vs base",
            "BM_Allocs  202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            "BM_Peak    102.0ns ± 2%       110.0ns    +7.84% (n=5) ¹ ²",
            "geomean         143.5ns       128.5ns   -10.51%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name            time/op       time/op  vs base",
            "BM_Allocs  202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            "BM_Peak    102.0ns ± 2%       110.0ns    +7.84% (n=5) ¹ ²",
            "geomean         143.5ns       128.5ns   -10.51%",
            *self.MEDIAN_FOOTNOTE,
            "",
            *self.MEMORY_NOTICE,
        ]
        self.assertEqual(
            report(
                [
                    *repetitions("BM_Allocs", 200.0, allocs=5),
                    *repetitions("BM_Peak", 100.0, peak_mem=500),
                ],
                [*aggregates("BM_Allocs", 150), *aggregates("BM_Peak", 110)],
            ),
            expected,
        )

        # It names one metric, if no benchmark lost the other one. A metric
        # of 0 is a metric like any other.
        tables = [
            "name           cpu/op        cpu/op  vs base",
            "BM_Lost  202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name          time/op       time/op  vs base",
            "BM_Lost  202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            *self.MEDIAN_FOOTNOTE,
        ]
        one_metric = "{} is not compared for the benchmarks marked ²:"
        for memory, notice in (
            ({"allocs": 5}, one_metric.format("allocs/op")),
            ({"peak_mem": 500}, one_metric.format("peak-mem(B)")),
            ({"allocs": 0, "peak_mem": 0}, self.MEMORY_NOTICE[0]),
        ):
            with self.subTest(memory=memory):
                self.assertEqual(
                    report(
                        repetitions("BM_Lost", 200.0, **memory),
                        aggregates("BM_Lost", 150),
                    ),
                    [*tables, "", notice, "aggregates have no memory metrics."],
                )

        # There is no notice and no second mark, if no input has memory
        # metrics, ...
        self.assertEqual(
            report(repetitions("BM_Lost", 200.0), aggregates("BM_Lost", 150)),
            [ln.replace(" ¹ ²", " ¹") for ln in tables],
        )
        # ... if both inputs only have the aggregates, ...
        expected = [
            "name      cpu/op   cpu/op  vs base",
            "BM_Lost  200.0ns  150.0ns   -25.00% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name     time/op  time/op  vs base",
            "BM_Lost  200.0ns  150.0ns   -25.00% (n=5) ¹",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            report(aggregates("BM_Lost", 200), aggregates("BM_Lost", 150)),
            expected,
        )
        # ... or if both have the repetitions, and only one has memory
        # metrics: a table needs the metric in both inputs, as for counters.
        expected = [
            "name           cpu/op        cpu/op  vs base",
            "BM_Lost  202.0ns ± 1%  212.0ns ± 1%    +4.95% (p=0.008 n=5)",
            "",
            "name          time/op       time/op  vs base",
            "BM_Lost  202.0ns ± 1%  212.0ns ± 1%    +4.95% (p=0.008 n=5)",
        ]
        self.assertEqual(
            report(
                repetitions("BM_Lost", 200.0, allocs=5, peak_mem=500),
                repetitions("BM_Lost", 210.0),
            ),
            expected,
        )

    def test_footnote_numbering(self):
        json1 = {
            "benchmarks": [
                # The repetitions of BM_Lost have both memory metrics.
                *(
                    self._make_run("BM_Lost", i, 200.0 + i, 200.0 + i, 5, 500)
                    for i in range(5)
                ),
                *self._make_aggregates("BM_Agg", 200, 200, 1, iterations=5),
                self._make_run("BM_ToZero", 0, 3.0, 3.0),
                self._make_run("BM_Zero", 0, 0.0, 0.0),
            ]
        }
        json2 = {
            "benchmarks": [
                *self._make_aggregates("BM_Lost", 150, 150, 1, iterations=5),
                *self._make_aggregates("BM_Agg", 100, 100, 1, iterations=5),
                self._make_run("BM_ToZero", 0, 0.0, 0.0),
                self._make_run("BM_Zero", 0, 0.0, 0.0),
            ]
        }
        # The marks are numbered in the order of their first use: the median
        # aggregate, the lost memory metrics (whose text is the memory
        # notice), the values of the geomean, and its ratios. Each footnote
        # is printed once. No line goes from zero to another value: this
        # would leave the geomean line without its last mark.
        expected = [
            "name             cpu/op        cpu/op  vs base",
            "BM_Lost    202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            "BM_Agg          200.0ns       100.0ns   -50.00% (n=5) ¹",
            "BM_ToZero       3.000ns       0.000ns  -100.00% (n=1)",
            "BM_Zero         0.000ns       0.000ns     0.00% (n=1)",
            "geomean               ³                       ? ³ ⁴",
            *self.MEDIAN_FOOTNOTE,
            "³ values must be >0 to compute geomean",
            "⁴ new / old must be >0 to compute geomean",
            "",
            "name            time/op       time/op  vs base",
            "BM_Lost    202.0ns ± 1%       150.0ns   -25.74% (n=5) ¹ ²",
            "BM_Agg          200.0ns       100.0ns   -50.00% (n=5) ¹",
            "BM_ToZero       3.000ns       0.000ns  -100.00% (n=1)",
            "BM_Zero         0.000ns       0.000ns     0.00% (n=1)",
            "geomean               ³                       ? ³ ⁴",
            *self.MEDIAN_FOOTNOTE,
            "³ values must be >0 to compute geomean",
            "⁴ new / old must be >0 to compute geomean",
            "",
            *self.MEMORY_NOTICE,
        ]
        self.assertEqual(
            print_benchstat_report(json1, json2, use_color=False), expected
        )

    def test_color(self):
        def make_json(median_ns, cpu_ns):
            return {
                "benchmarks": [
                    *self._make_aggregates(
                        "BM_Agg", median_ns, median_ns, 1, iterations=3
                    ),
                    *(
                        self._make_run("BM_Same", i, 99.0 + i, 99.0 + i)
                        for i in range(3)
                    ),
                    self._make_run("BM_Zero", 0, 50.0, cpu_ns),
                ]
            }

        # In these lines, {h} stands for the colour of a name, {c} for the
        # colour of an improvement, {w} for the colour of no real change, and
        # {e} for the end of a colour. '~' and '?' have no colour, and
        # neither have the marks and the footnotes.
        expected = [
            "name           cpu/op        cpu/op  vs base",
            "{h}BM_Agg {e}       200.0ns       100.0ns  {c} -50.00%{e} (n=3) ¹",
            "{h}BM_Same{e}  100.0ns ± 1%  100.0ns ± 1%         ~{e}"
            " (p=1.000 n=3)",
            "{h}BM_Zero{e}       0.000ns       3.000ns         ?{e} (n=1)",
            "{h}geomean{e}             ²       31.07ns         ?{e}",
            *self.MEDIAN_FOOTNOTE,
            "² values must be >0 to compute geomean",
            "",
            "name          time/op       time/op  vs base",
            "{h}BM_Agg {e}       200.0ns       100.0ns  {c} -50.00%{e} (n=3) ¹",
            "{h}BM_Same{e}  100.0ns ± 1%  100.0ns ± 1%         ~{e}"
            " (p=1.000 n=3)",
            "{h}BM_Zero{e}       50.00ns       50.00ns  {w}   0.00%{e} (n=1)",
            "{h}geomean{e}       100.0ns       79.37ns  {c} -20.63%{e}",
            *self.MEDIAN_FOOTNOTE,
        ]
        colors = {"h": "\033[92m", "c": "\033[96m", "w": "\033[97m"}
        self.assertEqual(
            print_benchstat_report(
                make_json(200, 0.0), make_json(100, 3.0), use_color=True
            ),
            [ln.format(e="\033[0m", **colors) for ln in expected],
        )

    def test_inputs_not_modified(self):
        results = self._load_input("test6_run.json")
        for json1, json2 in (
            (
                self._load_input("test1_run1.json"),
                self._load_input("test1_run2.json"),
            ),
            (results, self._remove_repetitions(results)),
            (self._remove_repetitions(results), results),
        ):
            copies = copy.deepcopy((json1, json2))
            print_benchstat_report(json1, json2, use_color=False)
            self.assertEqual((json1, json2), copies)

    def test_real_output_with_and_without_repetitions(self):
        # This input was written by the test program repetitions_test. The
        # first repetition of its last benchmark failed.
        with_repetitions = self._load_input("test6_run.json")
        aggregates_only = self._remove_repetitions(with_repetitions)

        # The values and n are the same in the three reports: the median
        # aggregates of the library agree with the medians of the tool. The
        # names are long: each line of a table is written in two parts.
        expected = [
            "name                                        cpu/op         cpu/op"
            "  vs base",
            "BM_ExplicitRepetitions/repeats:2      1.250ns ± 0%   1.250ns ± 0%"
            "         ~ (p=1.000 n=2)",
            "BM_ImplicitRepetitions                1.254ns ± 2%   1.254ns ± 2%"
            "         ~ (p=1.000 n=4)",
            "BM_SkippedFirstRepetition/repeats:3  1.860us ± 11%  1.860us ± 11%"
            "         ~ (p=1.000 n=2)",
            "geomean                                    14.29ns        14.29ns"
            "    +0.00%",
            "",
            "name                                       time/op        time/op"
            "  vs base",
            "BM_ExplicitRepetitions/repeats:2      1.250ns ± 0%   1.250ns ± 0%"
            "         ~ (p=1.000 n=2)",
            "BM_ImplicitRepetitions                1.254ns ± 2%   1.254ns ± 2%"
            "         ~ (p=1.000 n=4)",
            "BM_SkippedFirstRepetition/repeats:3  2.146us ± 22%  2.146us ± 22%"
            "         ~ (p=1.000 n=2)",
            "geomean                                    14.98ns        14.98ns"
            "    +0.00%",
        ]
        self.assertEqual(
            print_benchstat_report(
                with_repetitions, with_repetitions, use_color=False
            ),
            expected,
        )

        expected = [
            "name                                  cpu/op   cpu/op  vs base",
            "BM_ExplicitRepetitions/repeats:2     1.250ns  1.250ns"
            "     0.00% (n=2) ¹",
            "BM_ImplicitRepetitions               1.254ns  1.254ns"
            "     0.00% (n=4) ¹",
            "BM_SkippedFirstRepetition/repeats:3  1.860us  1.860us"
            "     0.00% (n=2) ¹",
            "geomean                              14.29ns  14.29ns    +0.00%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name                                 time/op  time/op  vs base",
            "BM_ExplicitRepetitions/repeats:2     1.250ns  1.250ns"
            "     0.00% (n=2) ¹",
            "BM_ImplicitRepetitions               1.254ns  1.254ns"
            "     0.00% (n=4) ¹",
            "BM_SkippedFirstRepetition/repeats:3  2.146us  2.146us"
            "     0.00% (n=2) ¹",
            "geomean                              14.98ns  14.98ns    +0.00%",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(
                aggregates_only, aggregates_only, use_color=False
            ),
            expected,
        )

        # The library and the tool do not do the arithmetic in the same
        # order: a median aggregate can differ from the median of the
        # repetitions in the last bit. The values are printed the same then,
        # but they are not equal, so their change has a sign. The same goes
        # for the geomean line.
        expected = [
            "name                                        cpu/op         cpu/op"
            "  vs base",
            "BM_ExplicitRepetitions/repeats:2      1.250ns ± 0%        1.250ns"
            "    -0.00% (n=2) ¹",
            "BM_ImplicitRepetitions                1.254ns ± 2%        1.254ns"
            "     0.00% (n=4) ¹",
            "BM_SkippedFirstRepetition/repeats:3  1.860us ± 11%        1.860us"
            "    -0.00% (n=2) ¹",
            "geomean                                    14.29ns        14.29ns"
            "    -0.00%",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name                                       time/op        time/op"
            "  vs base",
            "BM_ExplicitRepetitions/repeats:2      1.250ns ± 0%        1.250ns"
            "    -0.00% (n=2) ¹",
            "BM_ImplicitRepetitions                1.254ns ± 2%        1.254ns"
            "    +0.00% (n=4) ¹",
            "BM_SkippedFirstRepetition/repeats:3  2.146us ± 22%        2.146us"
            "     0.00% (n=2) ¹",
            "geomean                                    14.98ns        14.98ns"
            "    +0.00%",
            *self.MEDIAN_FOOTNOTE,
        ]
        self.assertEqual(
            print_benchstat_report(
                with_repetitions, aggregates_only, use_color=False
            ),
            expected,
        )


if __name__ == "__main__":
    unittest.main()

# vim: tabstop=4 expandtab shiftwidth=4 softtabstop=4
# kate: tab-width: 4; replace-tabs on; indent-width 4; tab-indents: off;
# kate: indent-mode python; remove-trailing-spaces modified;

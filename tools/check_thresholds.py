#!/usr/bin/env python3
"""Check saved benchmark results against absolute timing limits."""

import argparse
import json
import math
import sys
from fractions import Fraction

from gbench import util

TIME_UNITS = {"s": 1, "ms": 1000, "us": 1000000, "ns": 1000000000}
METRICS = ("real_time", "cpu_time")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate threshold key: {key!r}")
        result[key] = value
    return result


def valid_time(value):
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and value >= 0
        and (isinstance(value, int) or math.isfinite(value))
    )


def load_thresholds(filename):
    with open(filename) as stream:
        thresholds = json.load(stream, object_pairs_hook=unique_object)
    if not isinstance(thresholds, dict) or not thresholds:
        raise ValueError("thresholds must be a nonempty object")
    for name, limits in thresholds.items():
        if not name or not isinstance(limits, dict):
            raise ValueError(f"invalid threshold entry: {name!r}")
        unknown = limits.keys() - {"time_unit", *METRICS}
        if unknown:
            raise ValueError(
                f"{name}: unknown threshold fields: {sorted(unknown)}"
            )
        unit = limits.get("time_unit")
        if not isinstance(unit, str) or unit not in TIME_UNITS:
            raise ValueError(f"{name}: time_unit must be s, ms, us, or ns")
        if not any(metric in limits for metric in METRICS):
            raise ValueError(f"{name}: specify real_time and/or cpu_time")
        for metric in METRICS:
            if metric in limits and not valid_time(limits[metric]):
                raise ValueError(
                    f"{name}: {metric} must be finite and nonnegative"
                )
    return thresholds


def check_row(row, limits):
    if row.get("skipped") or row.get("error_occurred"):
        return ["benchmark skipped or errored"]
    if (
        row.get("run_type") == "aggregate"
        and row.get("aggregate_unit") != "time"
    ):
        return ["aggregate_unit must be time"]
    unit = row.get("time_unit")
    if not isinstance(unit, str) or unit not in TIME_UNITS:
        return ["missing or invalid time_unit"]
    failures = []
    for metric in METRICS:
        if metric not in limits:
            continue
        value = row.get(metric)
        if not valid_time(value):
            failures.append(f"{metric} is missing, nonfinite, or invalid")
            continue
        limit = limits[metric]
        # Exact ratios avoid overflow and rounding at unit boundaries.
        observed = Fraction(str(value)) / TIME_UNITS[unit]
        maximum = Fraction(str(limit)) / TIME_UNITS[limits["time_unit"]]
        if observed > maximum:
            failures.append(
                f"{metric}: {value} {unit} > {limit} {limits['time_unit']}"
            )
    return failures


def check_thresholds(results, thresholds):
    """Return (passed, output lines) for validated results and thresholds."""
    rows_by_name: dict[str, list[tuple[int, dict]]] = {}
    for index, row in enumerate(results["benchmarks"]):
        rows_by_name.setdefault(row.get("name"), []).append((index, row))
    passed = True
    lines: list[str] = []
    for name, limits in thresholds.items():
        rows = rows_by_name.get(name, [])
        failures = []
        if not rows:
            failures.append("no matching results")
        for index, row in rows:
            label = f"row {index}"
            if "repetition_index" in row:
                label += f", repetition {row['repetition_index']}"
            failures.extend(
                f"{label}: {failure}" for failure in check_row(row, limits)
            )
        if failures:
            passed = False
            lines.extend(f"FAIL {name}: {failure}" for failure in failures)
        else:
            lines.append(f"PASS {name}: {len(rows)} result(s) checked")
    return passed, lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", help="benchmark JSON output file")
    parser.add_argument(
        "thresholds", help="JSON file of absolute timing limits"
    )
    args = parser.parse_args()
    try:
        thresholds = load_thresholds(args.thresholds)
        results = util.load_benchmark_results(args.results, None)
        passed, lines = check_thresholds(results, thresholds)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Render Google Benchmark JSON as a Markdown table."""

import argparse
import decimal
import json
import sys

_HEADINGS = (
    "Benchmark",
    "Repetition index",
    "Real time",
    "CPU time",
    "Iterations",
    "Notes",
)
_ESCAPE = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        "|": "&#124;",
        "\\": "&#92;",
        chr(96): "&#96;",
        "*": "&#42;",
        "_": "&#95;",
        "[": "&#91;",
        "]": "&#93;",
        "~": "&#126;",
    }
)


def _row(fields):
    cells = [
        " ".join(str(value).splitlines()).translate(_ESCAPE) for value in fields
    ]
    return "| " + " | ".join(cells) + " |"


def _measurement(value, unit):
    if value is None:
        return ""
    return f"{value} {unit}" if unit else str(value)


def _percentage(value):
    if value is None:
        return ""
    number = format(decimal.Decimal(str(value)) * 100, "f")
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return number + "%"


def _fields(row, counters):
    iterations = row.get("iterations", "")
    notes = row.get("label", "")
    percent = row.get("aggregate_unit") == "percentage"
    if row.get("error_occurred"):
        real = cpu = iterations = ""
        notes = "Error: " + str(row.get("error_message", ""))
    elif row.get("skipped"):
        real = cpu = iterations = ""
        notes = "Skipped: " + str(row.get("skip_message", ""))
    elif "big_o" in row:
        unit = row.get("time_unit", "")
        coefficient_unit = f"{unit} / {row['big_o']}" if unit else row["big_o"]
        real = _measurement(row.get("real_coefficient"), coefficient_unit)
        cpu = _measurement(row.get("cpu_coefficient"), coefficient_unit)
    elif "rms" in row:
        real = ""
        cpu = _percentage(row["rms"])
        notes = "RMS (CPU)"
    elif percent:
        real = _percentage(row.get("real_time"))
        cpu = _percentage(row.get("cpu_time"))
    else:
        unit = row.get("time_unit", "")
        real = _measurement(row.get("real_time"), unit)
        cpu = _measurement(row.get("cpu_time"), unit)
    fields = (
        row["name"],
        row.get("repetition_index", ""),
        real,
        cpu,
        iterations,
        notes,
    )
    if row.get("error_occurred") or row.get("skipped"):
        return fields + ("",) * len(counters)
    if percent:
        return fields + tuple(_percentage(row.get(key)) for key in counters)
    return fields + tuple(row.get(key, "") for key in counters)


def render(report, counters=()):
    """Render one row per benchmark record, retaining its source order."""
    if not isinstance(report, dict) or not isinstance(
        report.get("benchmarks"), list
    ):
        raise ValueError(
            "expected a benchmark JSON object with a benchmarks array"
        )
    counters = tuple(counters)
    headings = _HEADINGS + counters
    lines = [_row(headings), _row(("---",) * len(headings))]
    for i, record in enumerate(report["benchmarks"], 1):
        if not isinstance(record, dict) or not isinstance(
            record.get("name"), str
        ):
            raise ValueError(f"benchmark record {i} has no name")
        lines.append(_row(_fields(record, counters)))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "json_file",
        nargs="?",
        default="-",
        help="Google Benchmark JSON file, or - for standard input",
    )
    parser.add_argument(
        "--counter",
        action="append",
        default=[],
        metavar="NAME",
        help="add a column for this user counter (repeatable)",
    )
    args = parser.parse_args(argv)
    try:
        if args.json_file == "-":
            report = json.load(sys.stdin.buffer, parse_float=decimal.Decimal)
        else:
            with open(args.json_file, "rb") as stream:
                report = json.load(stream, parse_float=decimal.Decimal)
        output = render(report, args.counter)
    except (OSError, ValueError, decimal.InvalidOperation) as exc:
        parser.error(str(exc))
    sys.stdout.buffer.write(output.encode("utf-8"))


if __name__ == "__main__":
    main()

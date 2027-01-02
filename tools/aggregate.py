"""Pool raw repetitions from Google Benchmark JSON runs of the same workload."""

import argparse
import json


def read_runs(path):
    with open(path, encoding="utf-8") as source:
        report = json.load(source)
    if not isinstance(report, dict) or not isinstance(
        report.get("benchmarks"), list
    ):
        raise ValueError(f"{path}: expected a benchmarks array")
    context = report.get("context", {})
    if not isinstance(context, dict) or context.get("json_schema_version", 1) != 1:
        raise ValueError(f"{path}: invalid or unsupported benchmark context")
    # These describe an individual run, not the common setup.
    context = {k: v for k, v in context.items() if k not in ("date", "load_avg")}
    runs = {}
    for index, row in enumerate(report["benchmarks"]):
        location = f"{path}: benchmark row {index}"
        if not isinstance(row, dict):
            raise ValueError(f"{location}: expected a JSON object")
        run_type = row.get("run_type", "iteration")
        if run_type == "aggregate" or (
            "run_type" not in row and isinstance(row.get("aggregate_name"), str)
        ):
            continue
        if run_type != "iteration":
            raise ValueError(f"{location}: unknown run type {run_type!r}")
        if row.get("skipped") or row.get("error_occurred"):
            raise ValueError(f"{location}: skipped or failed repetition")
        name = row.get("run_name", row.get("name"))
        if not isinstance(name, str) or not name:
            raise ValueError(f"{location}: expected a benchmark name")
        if any(
            type(row.get(key)) not in (int, float)
            for key in ("cpu_time", "real_time")
        ):
            raise ValueError(f"{location}: expected numeric CPU and real timings")
        if row.get("time_unit") not in ("ns", "us", "ms", "s"):
            raise ValueError(f"{location}: expected a valid time unit")
        runs.setdefault(name, []).append(row)
    if not runs:
        raise ValueError(f"{path}: no raw benchmark repetitions")
    return context, runs


def merge_runs(paths):
    context = None
    combined = {}
    identities = {}
    for path in paths:
        current_context, runs = read_runs(path)
        if context is None:
            context = current_context
        elif context != current_context:
            raise ValueError(f"{path}: benchmark context differs from the first input")
        if combined and combined.keys() != runs.keys():
            raise ValueError(f"{path}: benchmark names differ from the first input")
        for name, rows in runs.items():
            if any("repetition_index" in row or "repetitions" in row for row in rows):
                indices = [row.get("repetition_index") for row in rows]
                if (
                    any(type(i) is not int for i in indices)
                    or sorted(indices) != list(range(len(rows)))
                    or any(
                        type(row.get("repetitions")) is not int
                        or row["repetitions"] != len(rows)
                        for row in rows
                    )
                ):
                    raise ValueError(
                        f"{path}: incomplete repetition sequence for {name!r}"
                    )
                rows = sorted(rows, key=lambda row: row["repetition_index"])
            for row in rows:
                identity = tuple(row.get(key) for key in (
                    "time_unit", "threads", "family_index", "per_family_instance_index"
                ))
                if identity != identities.setdefault(name, identity):
                    raise ValueError(
                        f"{path}: time unit or run identity differs for {name!r}"
                    )
                combined.setdefault(name, []).append(row)
    benchmarks = []
    for name, rows in combined.items():
        for index, row in enumerate(rows):
            benchmarks.append(dict(
                row, name=row.get("name", name), run_name=name,
                run_type="iteration", repetitions=len(rows), repetition_index=index,
            ))
    return {"context": context, "benchmarks": benchmarks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "inputs", nargs="+", help="JSON reports from the same build and setup"
    )
    args = parser.parse_args()
    if len(args.inputs) < 2:
        parser.error("at least two JSON reports are required")
    try:
        # Serialize after validation so a bad input does not produce partial JSON.
        output = json.dumps(merge_runs(args.inputs), indent=2, allow_nan=False)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(output)


if __name__ == "__main__":
    main()

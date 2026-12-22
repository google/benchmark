import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).absolute().parent
SCRIPT = TOOLS / "aggregate.py"
OFFICIAL = TOOLS / "gbench" / "Inputs" / "test1_run1.json"


class AggregateTest(unittest.TestCase):
    def raw(self, i, n):
        return {"name": "BM_work", "run_name": "BM_work", "run_type": "iteration",
                "repetitions": n, "repetition_index": i, "threads": 1,
                "family_index": 0, "per_family_instance_index": 0,
                "iterations": 100, "real_time": i + 0.5,
                "cpu_time": i + 1, "time_unit": "ns", "custom": 2 * i}

    def report(self, n, date):
        return {"context": {"date": date, "host_name": "host",
                            "executable": "./bench", "json_schema_version": 1,
                            "load_avg": [0.25]},
                "benchmarks": list(reversed([self.raw(i, n) for i in range(n)]))}

    def run_cli(self, lhs, rhs):
        with tempfile.TemporaryDirectory() as tmp:
            files = [Path(tmp) / name for name in ("one.json", "two.json")]
            for target, data in zip(files, (lhs, rhs)):
                target.write_text(json.dumps(data), encoding="utf-8")
            return subprocess.run(
                [sys.executable, "-I", str(SCRIPT), *map(str, files)],
                capture_output=True,
                text=True,
            )

    def check_error(self, a, b, diagnostic):
        r = self.run_cli(a, b)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertIn(diagnostic, r.stderr)

    def test_two_runs_and_old_aggregates(self):
        a, b = self.report(10, "yesterday"), self.report(20, "today")
        b["context"]["load_avg"] = [0.5]
        b["benchmarks"].append({"name": "BM_work_mean", "run_type": "aggregate"})
        r = self.run_cli(a, b)
        self.assertEqual(r.returncode, 0, r.stderr)
        output = json.loads(r.stdout)
        self.assertEqual(output["context"], {"host_name": "host",
                         "executable": "./bench", "json_schema_version": 1})
        rows = output["benchmarks"]
        self.assertEqual(len(rows), 30)
        self.assertEqual([r["repetitions"] for r in rows], [30] * 30)
        self.assertEqual([r["repetition_index"] for r in rows], list(range(30)))
        raw_indices = list(range(10)) + list(range(20))
        self.assertEqual([r["real_time"] for r in rows], [i + 0.5 for i in raw_indices])
        self.assertEqual([r["cpu_time"] for r in rows], [i + 1 for i in raw_indices])
        self.assertEqual([r["iterations"] for r in rows], [100] * 30)
        self.assertEqual([r["custom"] for r in rows], [2 * i for i in raw_indices])

    def test_interleaved_groups(self):
        a, b = self.report(2, "a"), self.report(3, "b")
        for report in (a, b):
            other = [dict(row, name="BM_other", run_name="BM_other", family_index=1)
                     for row in report["benchmarks"]]
            report["benchmarks"] = [
                row for pair in zip(report["benchmarks"], other) for row in pair
            ]
        result = self.run_cli(a, b)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)["benchmarks"]
        self.assertEqual([r["run_name"] for r in rows], ["BM_work"] * 5 + ["BM_other"] * 5)
        self.assertEqual([r["repetition_index"] for r in rows], list(range(5)) * 2)
        self.assertEqual([r["repetitions"] for r in rows], [5] * 10)

    def test_legacy_first_party_row(self):
        d = json.loads(OFFICIAL.read_text(encoding="utf-8"))
        d["benchmarks"] = [b for b in d["benchmarks"] if b["name"] == "BM_SameTimes"]
        r = self.run_cli(d, d)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)["benchmarks"]
        self.assertEqual([x["real_time"] for x in out],
                         [d["benchmarks"][0]["real_time"]] * 2)
        self.assertEqual([x["repetition_index"] for x in out], [0, 1])

    def test_compatible_units(self):
        a, b = self.report(2, "a"), self.report(2, "b")
        b["benchmarks"][0]["time_unit"] = "ms"
        self.check_error(a, b, "time unit or run identity differs")

    def test_same_context(self):
        a, b = self.report(2, "a"), self.report(2, "b")
        b["context"]["executable"] = "./different"
        self.check_error(a, b, "benchmark context differs")

    def test_complete_repetitions(self):
        a, b = self.report(2, "a"), self.report(2, "b")
        b["benchmarks"].pop()
        self.check_error(a, b, "incomplete repetition sequence")

    def test_skipped_or_failed(self):
        a, b = self.report(2, "a"), self.report(2, "b")
        for flag in ("skipped", "error_occurred"):
            bad = copy.deepcopy(b)
            bad["benchmarks"][1][flag] = True
            self.check_error(a, bad, "skipped or failed repetition")

    def test_same_benchmark_set(self):
        a, b = self.report(2, "a"), self.report(2, "b")
        for row in b["benchmarks"]:
            row["name"] = row["run_name"] = "BM_other"
        self.check_error(a, b, "benchmark names differ")


if __name__ == "__main__":
    unittest.main()

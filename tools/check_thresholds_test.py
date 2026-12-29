"""Tests for the absolute timing threshold checker."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_thresholds as checker


class TestThresholds(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.results_file = Path(directory.name) / "results.json"
        self.thresholds_file = Path(directory.name) / "thresholds.json"
        self.row = {
            "name": "BM_Test",
            "real_time": 10,
            "cpu_time": 8,
            "time_unit": "ns",
        }
        self.limits = {"time_unit": "ns", "real_time": 10}

    def check(self, rows, limits=None):
        return checker.check_thresholds(
            {"benchmarks": rows},
            {"BM_Test": self.limits if limits is None else limits},
        )

    def test_limits_and_equality(self):
        for metric in ("real_time", "cpu_time"):
            for value, expected in [
                (0, True),
                (9.5, True),
                (10, True),
                (11, False),
            ]:
                with self.subTest(metric=metric, value=value):
                    passed, lines = self.check(
                        [{**self.row, metric: value}],
                        {"time_unit": "ns", metric: 10},
                    )
                    self.assertEqual(passed, expected)
                    if not expected:
                        self.assertIn(f"{metric}: 11 ns > 10 ns", lines[0])
        self.assertFalse(
            self.check([self.row], {**self.limits, "cpu_time": 7})[0]
        )
        self.assertTrue(
            self.check(
                [{**self.row, "real_time": 0}], {**self.limits, "real_time": 0}
            )[0]
        )

    def test_unit_conversion(self):
        one_second = [
            ("s", 1),
            ("ms", 1000),
            ("us", 1000000),
            ("ns", 1000000000),
        ]
        for unit, value in one_second:
            for limit_unit, limit in one_second:
                for factor, expected in [(0.5, True), (1, True), (1.5, False)]:
                    for metric in ("real_time", "cpu_time"):
                        with self.subTest(
                            unit=unit,
                            limit_unit=limit_unit,
                            factor=factor,
                            metric=metric,
                        ):
                            passed, _ = self.check(
                                [
                                    {
                                        **self.row,
                                        "time_unit": unit,
                                        metric: value * factor,
                                    }
                                ],
                                {"time_unit": limit_unit, metric: limit},
                            )
                            self.assertEqual(passed, expected)
        # Decimal equality must survive unit conversion without float noise.
        self.assertTrue(
            self.check(
                [{**self.row, "time_unit": "us", "real_time": 0.1}],
                {"time_unit": "ns", "real_time": 100},
            )[0]
        )
        self.assertFalse(
            self.check(
                [{**self.row, "time_unit": "s", "real_time": 1e308}],
                {"time_unit": "ns", "real_time": 1e308},
            )[0]
        )

    def test_repetitions_and_partial_coverage(self):
        rows = [self.row, {**self.row, "real_time": 11, "repetition_index": 1}]
        passed, lines = self.check(rows)
        self.assertFalse(passed)
        self.assertIn("repetition 1", lines[0])
        self.assertTrue(
            self.check([self.row, {**self.row, "name": "Other"}])[0]
        )
        self.assertFalse(self.check([])[0])
        self.assertFalse(self.check([{**self.row, "name": "BM_Test_mean"}])[0])

    def test_aggregates(self):
        for unit, expected in [
            ("time", True),
            ("percentage", False),
            (None, False),
        ]:
            with self.subTest(unit=unit):
                passed, _ = checker.check_thresholds(
                    {
                        "benchmarks": [
                            {
                                **self.row,
                                "name": "BM_Test_mean",
                                "run_type": "aggregate",
                                "aggregate_unit": unit,
                            }
                        ]
                    },
                    {"BM_Test_mean": self.limits},
                )
                self.assertEqual(passed, expected)

    def test_unusable_rows_fail_even_with_valid_repetition(self):
        for field, value in [
            ("skipped", True),
            ("error_occurred", True),
            ("time_unit", None),
            ("time_unit", []),
        ]:
            with self.subTest(field=field, value=value):
                self.assertFalse(
                    self.check([self.row, {**self.row, field: value}])[0]
                )
        for value in [None, True, "10", -1, float("nan"), float("inf")]:
            with self.subTest(value=value):
                self.assertFalse(
                    self.check([{**self.row, "real_time": value}])[0]
                )
        missing = dict(self.row)
        del missing["real_time"]
        self.assertFalse(self.check([missing])[0])

    def test_reports_all_failures_in_threshold_order(self):
        passed, lines = checker.check_thresholds(
            {"benchmarks": [self.row]},
            {
                "Missing": self.limits,
                "BM_Test": {**self.limits, "real_time": 1},
            },
        )
        self.assertFalse(passed)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("FAIL Missing:"))
        self.assertTrue(lines[1].startswith("FAIL BM_Test:"))

    def test_threshold_validation(self):
        invalid = [None, [], {}, {"": self.limits}, {"BM_Test": []}]
        invalid_limits = [
            {},
            {"time_unit": "ns"},
            {"real_time": 1},
            {**self.limits, "extra": 1},
        ]
        invalid_limits += [
            {**self.limits, "time_unit": unit}
            for unit in [[], {}, None, "minutes"]
        ]
        invalid_limits += [
            {**self.limits, metric: value}
            for metric in checker.METRICS
            for value in [None, True, "1", -1, float("nan"), float("inf")]
        ]
        invalid += [{"BM_Test": limits} for limits in invalid_limits]
        for value in invalid:
            with self.subTest(value=value):
                self.thresholds_file.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    checker.load_thresholds(self.thresholds_file)
        valid = {"BM_Test": {**self.limits, "cpu_time": 0}}
        self.thresholds_file.write_text(json.dumps(valid))
        self.assertEqual(checker.load_thresholds(self.thresholds_file), valid)

    def test_both_metrics_fail_and_later_success_does_not_reset_status(self):
        passed, lines = checker.check_thresholds(
            {"benchmarks": [self.row, {**self.row, "name": "Passing"}]},
            {
                "BM_Test": {"time_unit": "ns", "real_time": 9, "cpu_time": 7},
                "Passing": self.limits,
            },
        )
        self.assertFalse(passed)
        self.assertEqual(
            lines,
            [
                "FAIL BM_Test: row 0: real_time: 10 ns > 9 ns",
                "FAIL BM_Test: row 0: cpu_time: 8 ns > 7 ns",
                "PASS Passing: 1 result(s) checked",
            ],
        )

    def test_names_are_literal_and_run_name_is_not_used(self):
        name = "BM_Test/[1].+"
        rows = [
            {**self.row, "name": name, "run_name": "Different"},
            {
                **self.row,
                "name": "BM_Test/1x",
                "run_name": name,
                "real_time": 100,
            },
        ]
        passed, lines = checker.check_thresholds(
            {"benchmarks": rows}, {name: self.limits}
        )
        self.assertTrue(passed)
        self.assertEqual(lines, [f"PASS {name}: 1 result(s) checked"])
        for unmatched in [
            rows[1],
            {"run_name": name, "time_unit": "ns", "real_time": 1},
        ]:
            with self.subTest(row=unmatched):
                passed, lines = checker.check_thresholds(
                    {"benchmarks": [unmatched]}, {name: self.limits}
                )
                self.assertFalse(passed)
                self.assertEqual(lines, [f"FAIL {name}: no matching results"])

    def test_duplicate_keys_and_malformed_json(self):
        for text in [
            "",
            "{",
            '{"BM_Test": {}, "BM_Test": {}}',
            '{"BM_Test": {"real_time": 1, "real_time": 2}}',
        ]:
            with self.subTest(text=text):
                self.thresholds_file.write_text(text)
                with self.assertRaises(ValueError):
                    checker.load_thresholds(self.thresholds_file)

    def run_main(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                [
                    "check_thresholds.py",
                    str(self.results_file),
                    str(self.thresholds_file),
                ],
            ),
            patch("sys.stdout", stdout),
            patch("sys.stderr", stderr),
        ):
            status = checker.main()
        return status, stdout.getvalue() + stderr.getvalue()

    def test_file_errors_are_diagnostic(self):
        self.thresholds_file.write_text(json.dumps({"BM_Test": self.limits}))
        for text in [None, "", "{"]:
            with self.subTest(text=text):
                if text is not None:
                    self.results_file.write_text(text)
                status, output = self.run_main()
                self.assertEqual(status, 1)
                self.assertIn("ERROR:", output)
        self.thresholds_file.unlink()
        self.assertEqual(self.run_main()[0], 1)

    def run_cli(self):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(checker.__file__).resolve()),
                str(self.results_file),
                str(self.thresholds_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_exit_status_and_output(self):
        self.thresholds_file.write_text(json.dumps({"BM_Test": self.limits}))
        for rows, status, message in [
            ([self.row], 0, "PASS BM_Test"),
            ([{**self.row, "real_time": 11}], 1, "FAIL BM_Test"),
            ([], 1, "FAIL BM_Test: no matching results"),
            (
                [self.row, {**self.row, "skipped": True}],
                1,
                "FAIL BM_Test: row 1: benchmark skipped or errored",
            ),
            (
                [self.row, {**self.row, "error_occurred": True}],
                1,
                "FAIL BM_Test: row 1: benchmark skipped or errored",
            ),
            (None, 1, "expected top-level JSON object"),
        ]:
            with self.subTest(rows=rows):
                self.results_file.write_text(
                    json.dumps({"benchmarks": rows} if rows is not None else [])
                )
                result = self.run_cli()
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(message, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stdout + result.stderr)
        result = subprocess.run(
            [sys.executable, "-B", str(Path(checker.__file__).resolve())],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)

    def test_cli_rejects_invalid_thresholds(self):
        self.results_file.write_text(json.dumps({"benchmarks": [self.row]}))
        for text, message in [
            ("{", "ERROR:"),
            ("{}", "thresholds must be a nonempty object"),
            ('{"BM_Test": {}, "BM_Test": {}}', "duplicate threshold key"),
            (
                '{"BM_Test": {"time_unit": "ns", "real_time": -1}}',
                "real_time must be finite and nonnegative",
            ),
        ]:
            with self.subTest(text=text):
                self.thresholds_file.write_text(text)
                result = self.run_cli()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("PASS", result.stdout)

    def test_cli_with_existing_benchmark_fixture(self):
        self.results_file = (
            Path(__file__).resolve().parent
            / "gbench"
            / "Inputs"
            / "test1_run1.json"
        )
        for limit, status, verdict in [(10, 0, "PASS"), (9, 1, "FAIL")]:
            with self.subTest(limit=limit):
                self.thresholds_file.write_text(
                    json.dumps(
                        {
                            "BM_SameTimes": {
                                "time_unit": "ns",
                                "real_time": 10,
                                "cpu_time": 10,
                            },
                            "BM_100xFaster": {
                                "time_unit": "us",
                                "real_time": limit,
                                "cpu_time": limit,
                            },
                        }
                    )
                )
                result = self.run_cli()
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn("PASS BM_SameTimes", result.stdout)
                self.assertIn(f"{verdict} BM_100xFaster", result.stdout)
                self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()

"""Tests for the benchmark JSON-to-Markdown renderer."""

import decimal
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import render_markdown

_SCRIPT = Path(render_markdown.__file__)
_FIXTURE = _SCRIPT.parent / "gbench" / "Inputs" / "test1_run1.json"


class RenderMarkdownTest(unittest.TestCase):
    def test_rows_preserve_order_and_distinguish_repetitions(self):
        report = {
            "benchmarks": [
                {
                    "name": "BM|Example",
                    "repetition_index": 0,
                    "real_time": 7,
                    "cpu_time": 6,
                    "time_unit": "ns",
                    "iterations": 12,
                    "label": "sample\nsecond line",
                    "items_per_second": 8,
                },
                {
                    "name": "BM|Example",
                    "repetition_index": 1,
                    "real_time": 8,
                    "cpu_time": 7,
                    "time_unit": "ns",
                    "iterations": 12,
                },
            ]
        }
        output = render_markdown.render(report, ["items_per_second"])
        lines = output.splitlines()
        self.assertIn("items&#95;per&#95;second", lines[0])
        self.assertEqual(
            lines[2],
            "| BM&#124;Example | 0 | 7 ns | 6 ns | 12 | "
            "sample second line | 8 |",
        )
        self.assertEqual(
            lines[3], "| BM&#124;Example | 1 | 8 ns | 7 ns | 12 |  |  |"
        )

    def test_skips_are_not_displayed_as_zero_timings(self):
        report = {
            "benchmarks": [
                {
                    "name": "error",
                    "error_occurred": True,
                    "error_message": "setup",
                    "iterations": 0,
                    "real_time": 0,
                    "cpu_time": 0,
                    "time_unit": "ns",
                },
                {
                    "name": "skip",
                    "skipped": True,
                    "skip_message": "not requested",
                },
            ]
        }
        lines = render_markdown.render(report).splitlines()
        self.assertEqual(lines[2], "| error |  |  |  |  | Error: setup |")
        self.assertEqual(
            lines[3], "| skip |  |  |  |  | Skipped: not requested |"
        )

    def test_aggregate_ratios_rms_and_big_o(self):
        report = {
            "benchmarks": [
                {
                    "name": "test_cv",
                    "aggregate_unit": "percentage",
                    "real_time": 0.125,
                    "cpu_time": 0.04,
                    "time_unit": "ns",
                    "iterations": 3,
                    "rate": 0.03,
                },
                {
                    "name": "test_BigO",
                    "cpu_coefficient": 0.5,
                    "real_coefficient": 0.6,
                    "time_unit": "ns",
                    "big_o": "N",
                },
                {"name": "test_RMS", "rms": 0.02},
            ]
        }
        lines = render_markdown.render(report, ["rate"]).splitlines()
        self.assertEqual(
            lines[2], "| test&#95;cv |  | 12.5% | 4% | 3 |  | 3% |"
        )
        self.assertEqual(
            lines[3], "| test&#95;BigO |  | 0.6 ns / N | 0.5 ns / N |  |  |  |"
        )
        self.assertEqual(
            lines[4], "| test&#95;RMS |  |  | 2% |  | RMS (CPU) |  |"
        )

    def test_empty_and_missing_names(self):
        output = render_markdown.render({"benchmarks": []})
        self.assertEqual(len(output.splitlines()), 2)
        with self.assertRaisesRegex(ValueError, "benchmarks array"):
            render_markdown.render({})
        with self.assertRaisesRegex(ValueError, "record 1 has no name"):
            render_markdown.render({"benchmarks": [{}]})

    def test_file_and_standard_input_are_identical_utf8(self):
        data = json.dumps(
            {
                "benchmarks": [
                    {
                        "name": "例",
                        "real_time": 12,
                        "cpu_time": 10,
                        "time_unit": "us",
                    }
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")
        cmd = [sys.executable, "-I", "-B", str(_SCRIPT)]
        from_stdin = subprocess.run(
            cmd, input=data, check=True, capture_output=True
        )
        with tempfile.TemporaryDirectory() as stage:
            path = Path(stage) / "run.json"
            path.write_bytes(data)
            from_file = subprocess.run(
                cmd + [str(path)], check=True, capture_output=True
            )
        self.assertEqual(from_stdin.stdout, from_file.stdout)
        self.assertIn(
            "| 例 |  | 12 us | 10 us |  |  |\n".encode("utf-8"), from_file.stdout
        )
        self.assertEqual(from_stdin.stderr + from_file.stderr, b"")

    def test_existing_upstream_fixture(self):
        with _FIXTURE.open("rb") as stream:
            report = json.load(stream, parse_float=decimal.Decimal)
        lines = render_markdown.render(report).splitlines()
        self.assertEqual(len(lines), 20)
        self.assertEqual(
            lines[2], "| BM&#95;SameTimes |  | 10 ns | 10 ns | 1000 |  |"
        )
        self.assertEqual(
            lines[13],
            "| MyComplexityTest&#95;BigO |  | 6.4789275289789780 ns / N | "
            "4.2749856294592886 ns / N |  |  |",
        )
        self.assertEqual(
            lines[14],
            "| MyComplexityTest&#95;RMS |  |  | 0.45097802512472874% |  | "
            "RMS (CPU) |",
        )
        self.assertEqual(
            lines[18], "| BM&#95;skipped |  |  |  |  | Skipped: Some message |"
        )
        self.assertEqual(
            lines[19],
            "| BM&#95;error |  |  |  |  | Error: Something happened |",
        )


if __name__ == "__main__":
    unittest.main()

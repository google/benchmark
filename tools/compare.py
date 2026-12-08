#!/usr/bin/env python3

# type: ignore

"""
compare.py - versatile benchmark output compare tool
"""

import argparse
import contextlib
import gc
import io
import json
import os
import sys
import tempfile
import unittest
from argparse import ArgumentParser
from unittest.mock import patch

import gbench
from gbench import benchstat, report, util


def check_inputs(in1, in2, flags):
    """
    Perform checking on the user provided inputs and diagnose any abnormalities
    """
    try:
        in1_kind = util.check_input_file(in1)
        in2_kind = util.check_input_file(in2)
    except OSError as exc:
        print(f"Invalid input file: {exc}")
        sys.exit(1)
    output_file = util.find_benchmark_flag("--benchmark_out=", flags)
    output_type = util.find_benchmark_flag("--benchmark_out_format=", flags)
    if (
        in1_kind == util.IT_Executable
        and in2_kind == util.IT_Executable
        and output_file
    ):
        print(
            (
                "WARNING: '--benchmark_out=%s' will be passed to both "
                "benchmarks causing it to be overwritten"
            )
            % output_file
        )
    if in1_kind == util.IT_JSON and in2_kind == util.IT_JSON:
        # When both sides are JSON the only supported flag is
        # --benchmark_filter=
        for flag in util.remove_benchmark_flags("--benchmark_filter=", flags):
            print(
                "WARNING: passing %s has no effect since both "
                "inputs are JSON" % flag
            )
    if output_type is not None and output_type != "json":
        print(
            (
                "ERROR: passing '--benchmark_out_format=%s' to 'compare.py`"
                " is not supported."
            )
            % output_type
        )
        sys.exit(1)


def enable_virtual_terminal_processing():
    """
    On Windows, enable ENABLE_VIRTUAL_TERMINAL_PROCESSING on the console
    output handle to allow ANSI escape sequences to be rendered natively.
    Returns True if VT processing is enabled or on non-Windows; False otherwise.
    """
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
                return bool(
                    kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                )
            return False
        except Exception:
            return False
    return True


def should_use_color():
    """
    Determine whether terminal color output should be enabled by default.
    Follows the NO_COLOR specification (https://no-color.org/), verifies that
    stdout is a TTY, and checks that the Windows console supports VT processing.
    """
    if "NO_COLOR" in os.environ:
        return False
    if not hasattr(sys.stdout, "isatty") or not sys.stdout.isatty():
        return False
    if sys.platform == "win32":
        return enable_virtual_terminal_processing()
    return os.environ.get("TERM", "") != "dumb"


def create_parser():
    parser = ArgumentParser(
        description="versatile benchmark output compare tool"
    )

    parser.add_argument(
        "-a",
        "--display_aggregates_only",
        dest="display_aggregates_only",
        action="store_true",
        help="If there are repetitions, by default, we display everything - the"
        " actual runs, and the aggregates computed. Sometimes, it is "
        "desirable to only view the aggregates. E.g. when there are a lot "
        "of repetitions. Do note that only the display is affected. "
        "Internally, all the actual runs are still used, e.g. for U test. "
        "Has no effect on the '--format=benchstat' report.",
    )

    parser.add_argument(
        "--no-color",
        dest="color",
        default=should_use_color(),
        action="store_false",
        help="Do not use colors in the terminal output",
    )

    parser.add_argument(
        "-d",
        "--dump_to_json",
        dest="dump_to_json",
        help=(
            "Additionally, dump benchmark comparison output to this file in"
            " JSON format."
        ),
    )

    parser.add_argument(
        "--format",
        dest="output_format",
        choices=["default", "benchstat"],
        default="default",
        help=(
            "Output format to use: 'default' for the classic side-by-side"
            " table, or 'benchstat' for compact per-metric tables (cpu/op,"
            " time/op, one per user counter reported by both inputs,"
            " allocs/op, peak-mem(B)) with median ± 95%% CI (min-max"
            " spread for n < 6), U-test p-values, and geomean. The"
            " 'benchstat' report ignores --display_aggregates_only."
            " (default: 'default')"
        ),
    )

    utest = parser.add_argument_group()
    utest.add_argument(
        "--no-utest",
        dest="utest",
        default=True,
        action="store_false",
        help=(
            "The tool can do a two-tailed Mann-Whitney U test with the null"
            " hypothesis that it is equally likely that a randomly selected"
            " value from one sample will be less than or greater than a"
            " randomly selected value from a second sample.\nWARNING: requires"
            f" **LARGE** (no less than {report.UTEST_OPTIMAL_REPETITIONS})"
            " number of repetitions to be meaningful!\nThe test is being done"
            f" by default, if at least {report.UTEST_MIN_REPETITIONS}"
            " repetitions were done.\nThis option can disable the U Test."
        ),
    )
    alpha_default = 0.05
    utest.add_argument(
        "--alpha",
        dest="utest_alpha",
        default=alpha_default,
        type=float,
        help=(
            "significance level alpha. if the calculated p-value is below this"
            " value, then the result is said to be statistically significant"
            " and the null hypothesis is rejected.\n(default: %0.4f)"
        )
        % alpha_default,
    )

    subparsers = parser.add_subparsers(
        help="This tool has multiple modes of operation:", dest="mode"
    )

    parser_a = subparsers.add_parser(
        "benchmarks",
        help=(
            "The most simple use-case, compare all the output of these two"
            " benchmarks"
        ),
    )
    baseline = parser_a.add_argument_group("baseline", "The benchmark baseline")
    baseline.add_argument(
        "test_baseline",
        metavar="test_baseline",
        type=str,
        nargs=1,
        help="A benchmark executable or JSON output file",
    )
    contender = parser_a.add_argument_group(
        "contender", "The benchmark that will be compared against the baseline"
    )
    contender.add_argument(
        "test_contender",
        metavar="test_contender",
        type=str,
        nargs=1,
        help="A benchmark executable or JSON output file",
    )
    parser_a.add_argument(
        "benchmark_options",
        metavar="benchmark_options",
        nargs=argparse.REMAINDER,
        help="Arguments to pass when running benchmark executables",
    )

    parser_b = subparsers.add_parser(
        "filters", help="Compare filter one with the filter two of benchmark"
    )
    baseline = parser_b.add_argument_group("baseline", "The benchmark baseline")
    baseline.add_argument(
        "test",
        metavar="test",
        type=str,
        nargs=1,
        help="A benchmark executable or JSON output file",
    )
    baseline.add_argument(
        "filter_baseline",
        metavar="filter_baseline",
        type=str,
        nargs=1,
        help="The first filter, that will be used as baseline",
    )
    contender = parser_b.add_argument_group(
        "contender", "The benchmark that will be compared against the baseline"
    )
    contender.add_argument(
        "filter_contender",
        metavar="filter_contender",
        type=str,
        nargs=1,
        help="The second filter, that will be compared against the baseline",
    )
    parser_b.add_argument(
        "benchmark_options",
        metavar="benchmark_options",
        nargs=argparse.REMAINDER,
        help="Arguments to pass when running benchmark executables",
    )

    parser_c = subparsers.add_parser(
        "benchmarksfiltered",
        help=(
            "Compare filter one of first benchmark with filter two of the"
            " second benchmark"
        ),
    )
    baseline = parser_c.add_argument_group("baseline", "The benchmark baseline")
    baseline.add_argument(
        "test_baseline",
        metavar="test_baseline",
        type=str,
        nargs=1,
        help="A benchmark executable or JSON output file",
    )
    baseline.add_argument(
        "filter_baseline",
        metavar="filter_baseline",
        type=str,
        nargs=1,
        help="The first filter, that will be used as baseline",
    )
    contender = parser_c.add_argument_group(
        "contender", "The benchmark that will be compared against the baseline"
    )
    contender.add_argument(
        "test_contender",
        metavar="test_contender",
        type=str,
        nargs=1,
        help=(
            "The second benchmark executable or JSON output file, that will be"
            " compared against the baseline"
        ),
    )
    contender.add_argument(
        "filter_contender",
        metavar="filter_contender",
        type=str,
        nargs=1,
        help="The second filter, that will be compared against the baseline",
    )
    parser_c.add_argument(
        "benchmark_options",
        metavar="benchmark_options",
        nargs=argparse.REMAINDER,
        help="Arguments to pass when running benchmark executables",
    )

    return parser


def _parse_mode(parser, args):
    """Extract input paths, filters, and header from parsed CLI args."""
    if args.mode == "benchmarks":
        test_baseline = args.test_baseline[0]
        test_contender = args.test_contender[0]
        filter_baseline = ""
        filter_contender = ""

        # NOTE: if test_baseline == test_contender, you are analyzing the stdev

        description = "Comparing %s to %s" % (test_baseline, test_contender)
    elif args.mode == "filters":
        test_baseline = args.test[0]
        test_contender = args.test[0]
        filter_baseline = args.filter_baseline[0]
        filter_contender = args.filter_contender[0]

        # NOTE: if filter_baseline == filter_contender, you are analyzing the
        # stdev

        description = "Comparing %s to %s (from %s)" % (
            filter_baseline,
            filter_contender,
            args.test[0],
        )
    elif args.mode == "benchmarksfiltered":
        test_baseline = args.test_baseline[0]
        test_contender = args.test_contender[0]
        filter_baseline = args.filter_baseline[0]
        filter_contender = args.filter_contender[0]

        # NOTE: if test_baseline == test_contender and
        # filter_baseline == filter_contender, you are analyzing the stdev

        description = "Comparing %s (from %s) to %s (from %s)" % (
            filter_baseline,
            test_baseline,
            filter_contender,
            test_contender,
        )
    else:
        # should never happen
        print("Unrecognized mode of operation: '%s'" % args.mode)
        parser.print_help()
        exit(1)

    return (
        test_baseline,
        test_contender,
        filter_baseline,
        filter_contender,
        description,
    )


def _close_input_files(args):
    """Close argparse FileType('r') handles once their paths have been read."""
    for attr in ("test", "test_baseline", "test_contender"):
        for handle in getattr(args, attr, None) or ():
            if handle is not sys.stdin:
                handle.close()


def _validate_benchstat_args(parser, args):
    """Switch stdout to UTF-8 and validate benchstat-specific options."""
    if args.output_format != "benchstat":
        return
    # Switch stdout right after argument parsing so all output shares UTF-8.
    gbench.benchstat.use_utf8_output(sys.stdout)
    # Also rejects NaN because comparisons with NaN are False.
    if not 0.0 < args.utest_alpha < 1.0:
        parser.error(
            "--alpha must be greater than 0 and less than 1 with"
            " --format=benchstat"
        )


def _emit_report(args, json1, json2, diff_report, description):
    """Render the selected report format to stdout."""
    print(description)
    if args.output_format == "benchstat":
        gbench.benchstat.print_report(
            json1,
            json2,
            utest=args.utest,
            utest_alpha=args.utest_alpha,
            use_color=args.color,
        )
    else:
        for line in gbench.report.print_difference_report(
            diff_report,
            args.display_aggregates_only,
            args.utest,
            args.utest_alpha,
            args.color,
        ):
            print(line)


def main():
    # Parse the command line flags
    parser = create_parser()
    args, unknown_args = parser.parse_known_args()
    if args.mode is None:
        parser.print_help()
        exit(1)
    assert not unknown_args
    # Copy so += below does not mutate the parsed arguments list.
    benchmark_options = list(args.benchmark_options)
    (
        test_baseline,
        test_contender,
        filter_baseline,
        filter_contender,
        description,
    ) = _parse_mode(parser, args)
    _close_input_files(args)
    _validate_benchstat_args(parser, args)

    check_inputs(test_baseline, test_contender, benchmark_options)

    if args.output_format == "benchstat":
        if args.display_aggregates_only:
            # Print to stderr so piped benchstat tables stay clean.
            print(
                "WARNING: '--display_aggregates_only' has no effect on the "
                "'--format=benchstat' report",
                file=sys.stderr,
            )
    elif args.display_aggregates_only:
        # Only the default format filters displayed rows via this flag.
        benchmark_options += ["--benchmark_display_aggregates_only=true"]

    options_baseline = []
    options_contender = []

    if filter_baseline and filter_contender:
        options_baseline = ["--benchmark_filter=%s" % filter_baseline]
        options_contender = ["--benchmark_filter=%s" % filter_contender]

    # Run the benchmarks and report the results
    json1 = json1_orig = gbench.util.sort_benchmark_results(
        gbench.util.run_or_load_benchmark(
            test_baseline, benchmark_options + options_baseline
        )
    )
    json2 = json2_orig = gbench.util.sort_benchmark_results(
        gbench.util.run_or_load_benchmark(
            test_contender, benchmark_options + options_contender
        )
    )

    # Now, filter the benchmarks so that the difference report can work
    if filter_baseline and filter_contender:
        replacement = "[%s vs. %s]" % (filter_baseline, filter_contender)
        json1 = gbench.report.filter_benchmark(
            json1_orig, filter_baseline, replacement
        )
        json2 = gbench.report.filter_benchmark(
            json2_orig, filter_contender, replacement
        )

    # The difference report is needed for the default output and --dump_to_json.
    diff_report = None
    if args.output_format == "default" or args.dump_to_json is not None:
        diff_report = gbench.report.get_difference_report(
            json1, json2, args.utest
        )
    _emit_report(args, json1, json2, diff_report, description)

    # Optionally, diff and output to JSON
    if args.dump_to_json is not None:
        with open(args.dump_to_json, "w") as f_json:
            json.dump(diff_report, f_json, indent=1)


class TestParser(unittest.TestCase):
    def setUp(self):
        self.parser = create_parser()
        testInputs = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), "gbench", "Inputs"
        )
        self.testInput0 = os.path.join(testInputs, "test1_run1.json")
        self.testInput1 = os.path.join(testInputs, "test1_run2.json")

    def test_benchmarks_basic(self):
        parsed = self.parser.parse_args(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_basic_without_utest(self):
        parsed = self.parser.parse_args(
            ["--no-utest", "benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertFalse(parsed.utest)
        self.assertEqual(parsed.utest_alpha, 0.05)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_basic_display_aggregates_only(self):
        parsed = self.parser.parse_args(
            ["-a", "benchmarks", self.testInput0, self.testInput1]
        )
        self.assertTrue(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_basic_with_utest_alpha(self):
        parsed = self.parser.parse_args(
            ["--alpha=0.314", "benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.utest_alpha, 0.314)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_basic_without_utest_with_utest_alpha(self):
        parsed = self.parser.parse_args(
            [
                "--no-utest",
                "--alpha=0.314",
                "benchmarks",
                self.testInput0,
                self.testInput1,
            ]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertFalse(parsed.utest)
        self.assertEqual(parsed.utest_alpha, 0.314)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_with_remainder(self):
        parsed = self.parser.parse_args(
            ["benchmarks", self.testInput0, self.testInput1, "d"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.benchmark_options, ["d"])

    def test_benchmarks_with_remainder_after_doubleminus(self):
        parsed = self.parser.parse_args(
            ["benchmarks", self.testInput0, self.testInput1, "--", "e"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.benchmark_options, ["e"])

    def test_filters_basic(self):
        parsed = self.parser.parse_args(["filters", self.testInput0, "c", "d"])
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "filters")
        self.assertEqual(parsed.test[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.filter_contender[0], "d")
        self.assertFalse(parsed.benchmark_options)

    def test_filters_with_remainder(self):
        parsed = self.parser.parse_args(
            ["filters", self.testInput0, "c", "d", "e"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "filters")
        self.assertEqual(parsed.test[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.filter_contender[0], "d")
        self.assertEqual(parsed.benchmark_options, ["e"])

    def test_filters_with_remainder_after_doubleminus(self):
        parsed = self.parser.parse_args(
            ["filters", self.testInput0, "c", "d", "--", "f"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "filters")
        self.assertEqual(parsed.test[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.filter_contender[0], "d")
        self.assertEqual(parsed.benchmark_options, ["f"])

    def test_benchmarksfiltered_basic(self):
        parsed = self.parser.parse_args(
            ["benchmarksfiltered", self.testInput0, "c", self.testInput1, "e"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarksfiltered")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.filter_contender[0], "e")
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarksfiltered_with_remainder(self):
        parsed = self.parser.parse_args(
            [
                "benchmarksfiltered",
                self.testInput0,
                "c",
                self.testInput1,
                "e",
                "f",
            ]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarksfiltered")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.filter_contender[0], "e")
        self.assertEqual(parsed.benchmark_options[0], "f")

    def test_benchmarksfiltered_with_remainder_after_doubleminus(self):
        parsed = self.parser.parse_args(
            [
                "benchmarksfiltered",
                self.testInput0,
                "c",
                self.testInput1,
                "e",
                "--",
                "g",
            ]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarksfiltered")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.filter_contender[0], "e")
        self.assertEqual(parsed.benchmark_options[0], "g")

    def test_benchmarks_no_color_flag(self):
        parsed = self.parser.parse_args(
            ["--no-color", "benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.color)

    @patch.dict(os.environ, {"NO_COLOR": "1"})
    def test_benchmarks_color_default_no_color_env(self):
        parser = create_parser()
        parsed = parser.parse_args(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.color)

    @patch.dict(os.environ, {}, clear=True)
    @patch("sys.stdout.isatty", return_value=False)
    def test_benchmarks_color_default_not_a_tty(self, mock_isatty):
        parser = create_parser()
        parsed = parser.parse_args(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.color)

    @patch.dict(os.environ, {}, clear=True)
    @patch("compare.enable_virtual_terminal_processing", return_value=True)
    @patch("sys.stdout.isatty", return_value=True)
    def test_benchmarks_color_default_tty(self, mock_isatty, mock_vt):
        parser = create_parser()
        parsed = parser.parse_args(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertTrue(parsed.color)


class TestFormatOption(unittest.TestCase):
    """Tests for the --format CLI parser option."""

    def setUp(self):
        self.parser = create_parser()
        test_inputs = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), "gbench", "Inputs"
        )
        self.testInput0 = os.path.join(test_inputs, "test1_run1.json")
        self.testInput1 = os.path.join(test_inputs, "test1_run2.json")

    def parse_args(self, args):
        """Parse args and register opened FileType handles for cleanup."""
        parsed = self.parser.parse_args(args)
        for name in ("test", "test_baseline", "test_contender"):
            for input_file in getattr(parsed, name, []):
                self.addCleanup(input_file.close)
        return parsed

    def test_format_option(self):
        cases = (
            ([], "default"),
            (["--format=default"], "default"),
            (["--format=benchstat"], "benchstat"),
            (["--format", "benchstat"], "benchstat"),
        )
        for flag_args, expected in cases:
            with self.subTest(flag_args=flag_args):
                parsed = self.parse_args(
                    [*flag_args, "benchmarks", self.testInput0, self.testInput1]
                )
                self.assertEqual(parsed.output_format, expected)

    def test_invalid_format_option(self):
        with (
            self.assertRaises(SystemExit),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.parse_args(
                [
                    "--format=invalid",
                    "benchmarks",
                    self.testInput0,
                    self.testInput1,
                ]
            )


class TestMain(unittest.TestCase):
    """CLI integration tests for compare.py main() and --format=benchstat."""

    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tmp_dir = tmp_dir.name
        # baseline has two repetitions of BM_X and contender only has their
        # median aggregate.
        self.baseline = self.write_results(
            "baseline.json",
            [self.make_run("BM_X", 90.0), self.make_run("BM_X", 110.0)],
        )
        self.contender = self.write_results(
            "contender.json", [self.make_median("BM_X", 110.0, 2)]
        )

    def make_run(self, name, time_ns):
        """Build a minimal benchmark iteration JSON entry."""
        return {
            "name": name,
            "run_name": name,
            "run_type": "iteration",
            "iterations": 1000,
            "real_time": time_ns,
            "cpu_time": time_ns,
            "time_unit": "ns",
        }

    def make_median(self, name, time_ns, repetitions):
        """Build a minimal median aggregate JSON entry."""
        return {
            "name": f"{name}_median",
            "run_name": name,
            "run_type": "aggregate",
            "aggregate_name": "median",
            "aggregate_unit": "time",
            "iterations": repetitions,
            "real_time": time_ns,
            "cpu_time": time_ns,
            "time_unit": "ns",
        }

    def write_results(self, filename, benchmarks):
        """Write benchmark entries to a temporary JSON file."""
        path = os.path.join(self.tmp_dir, filename)
        with open(path, "w") as stream:
            json.dump({"benchmarks": benchmarks}, stream)
        return path

    def make_cp1251_stdout(self):
        """Create a cp1251 TextIOWrapper backed by an in-memory buffer."""
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="cp1251", newline="\n")
        self.addCleanup(stdout.close)
        return stdout, raw

    def run_main(self, args, stdout, stderr=None):
        """Run main() with redirected stdout/stderr and --no-color."""
        stderr_buf = stderr if stderr is not None else io.StringIO()
        with (
            patch.object(sys, "argv", ["compare.py", "--no-color", *args]),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr_buf),
        ):
            main()

    def test_benchstat_exact_output(self):
        stdout = io.StringIO()
        self.run_main(
            ["--format=benchstat", "benchmarks", self.baseline, self.contender],
            stdout,
        )
        # The benchstat report of these inputs contains non-ASCII characters
        # ('±' and the footnote mark '¹').
        median_footnote = (
            "¹ At least one input has only the aggregates of this benchmark:"
            " its median",
            "  aggregate is used (no ±), and there is no U test.",
        )
        expected = [
            f"Comparing {self.baseline} to {self.contender}",
            "name            cpu/op         cpu/op  vs base",
            "BM_X     100.0ns ± 10%        110.0ns   +10.00% (n=2) ¹",
            *median_footnote,
            "",
            "name           time/op        time/op  vs base",
            "BM_X     100.0ns ± 10%        110.0ns   +10.00% (n=2) ¹",
            *median_footnote,
            "",
        ]
        self.assertEqual(stdout.getvalue().split("\n"), expected)

    def test_benchstat_output_is_utf8(self):
        stdout, raw = self.make_cp1251_stdout()
        self.run_main(
            ["--format=benchstat", "benchmarks", self.baseline, self.contender],
            stdout,
        )
        self.assertEqual(stdout.encoding, "utf-8")
        stdout.flush()
        # The benchstat report of these inputs contains non-ASCII characters
        # ('±' and the footnote mark '¹').
        decoded = raw.getvalue().decode("utf-8")
        self.assertIn(f"Comparing {self.baseline} to {self.contender}", decoded)
        self.assertIn("±", decoded)
        self.assertIn("¹", decoded)

    def test_default_output_encoding_unchanged(self):
        stdout, raw = self.make_cp1251_stdout()
        self.run_main(["benchmarks", self.baseline, self.contender], stdout)
        self.assertEqual(stdout.encoding, "cp1251")
        stdout.flush()
        self.assertEqual(
            raw.getvalue().decode("cp1251").split("\n")[0],
            f"Comparing {self.baseline} to {self.contender}",
        )

    def test_benchstat_passes_options_to_print_report(self):
        with patch.object(benchstat, "print_report") as mock_print:
            self.run_main(
                [
                    "--format=benchstat",
                    "--no-utest",
                    "--alpha=0.01",
                    "benchmarks",
                    self.baseline,
                    self.contender,
                ],
                io.StringIO(),
            )
        mock_print.assert_called_once()
        _, kwargs = mock_print.call_args
        self.assertFalse(kwargs["utest"])
        self.assertEqual(kwargs["utest_alpha"], 0.01)
        self.assertFalse(kwargs["use_color"])

    def test_benchstat_skips_difference_report(self):
        with patch.object(report, "get_difference_report") as mock_diff:
            self.run_main(
                [
                    "--format=benchstat",
                    "benchmarks",
                    self.baseline,
                    self.contender,
                ],
                io.StringIO(),
            )
        mock_diff.assert_not_called()

    def test_benchstat_rejects_invalid_alpha(self):
        stderr = io.StringIO()
        with (
            patch.object(
                gbench.util,
                "run_or_load_benchmark",
                wraps=gbench.util.run_or_load_benchmark,
            ) as mock_load,
            self.assertRaises(SystemExit) as cm,
        ):
            self.run_main(
                [
                    "--alpha=1",
                    "--format=benchstat",
                    "benchmarks",
                    self.baseline,
                    self.contender,
                ],
                io.StringIO(),
                stderr,
            )
        self.assertEqual(cm.exception.code, 2)
        mock_load.assert_not_called()
        self.assertIn("--alpha", stderr.getvalue())

        with patch.object(
            gbench.util,
            "run_or_load_benchmark",
            wraps=gbench.util.run_or_load_benchmark,
        ) as mock_load:
            self.run_main(
                ["--alpha=1", "benchmarks", self.baseline, self.contender],
                io.StringIO(),
            )
        self.assertTrue(mock_load.called)

    def test_benchstat_display_aggregates_only_warning_on_stderr(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(
            gbench.util,
            "run_or_load_benchmark",
            wraps=gbench.util.run_or_load_benchmark,
        ) as mock_load:
            self.run_main(
                [
                    "-a",
                    "--format=benchstat",
                    "benchmarks",
                    self.baseline,
                    self.contender,
                ],
                stdout,
                stderr,
            )
        warning = (
            "WARNING: '--display_aggregates_only' has no effect on the "
            "'--format=benchstat' report"
        )
        self.assertIn(warning, stderr.getvalue())
        self.assertNotIn("WARNING:", stdout.getvalue())
        for call in mock_load.call_args_list:
            _, passed_options = call.args
            self.assertNotIn(
                "--benchmark_display_aggregates_only=true", passed_options
            )

    def test_benchstat_dump_to_json(self):
        # Both inputs have the repetitions of the benchmark here so that the
        # default report has something to compare.
        contender = self.write_results(
            "repetitions.json",
            [self.make_run("BM_X", 100.0), self.make_run("BM_X", 120.0)],
        )
        dump = os.path.join(self.tmp_dir, "dump.json")
        self.run_main(
            [
                "--format=benchstat",
                f"--dump_to_json={dump}",
                "benchmarks",
                self.baseline,
                contender,
            ],
            io.StringIO(),
        )
        with open(dump) as stream:
            dumped = json.load(stream)
        json1, json2 = (
            util.sort_benchmark_results(util.load_benchmark_results(name, None))
            for name in (self.baseline, contender)
        )
        self.assertEqual(
            dumped, report.get_difference_report(json1, json2, True)
        )

    def test_benchstat_filters_mode(self):
        family_a = [self.make_run("BM_A/8", 100.0)]
        family_b = [self.make_median("BM_B/8", 110.0, 2)]
        combined = self.write_results("families.json", family_a + family_b)
        stdout = io.StringIO()
        self.run_main(
            ["--format=benchstat", "filters", combined, "BM_A", "BM_B"],
            stdout,
        )
        self.assertIn(
            f"Comparing BM_A to BM_B (from {combined})", stdout.getvalue()
        )
        self.assertIn("[BM_A vs. BM_B]/8", stdout.getvalue())

    def test_benchstat_benchmarksfiltered_mode(self):
        file_a = self.write_results(
            "family_a.json", [self.make_run("BM_A/8", 100.0)]
        )
        file_b = self.write_results(
            "family_b.json", [self.make_median("BM_B/8", 110.0, 2)]
        )
        stdout = io.StringIO()
        self.run_main(
            [
                "--format=benchstat",
                "benchmarksfiltered",
                file_a,
                "BM_A",
                file_b,
                "BM_B",
            ],
            stdout,
        )
        self.assertIn(
            f"Comparing BM_A (from {file_a}) to BM_B (from {file_b})",
            stdout.getvalue(),
        )
        self.assertIn("[BM_A vs. BM_B]/8", stdout.getvalue())

    def test_benchstat_benchmark_filter_on_results_files(self):
        baseline = self.write_results(
            "base_two.json",
            [
                self.make_run("BM_Drop", 50.0),
                self.make_median("BM_Keep", 100.0, 3),
            ],
        )
        contender = self.write_results(
            "cont_two.json",
            [
                self.make_run("BM_Drop", 60.0),
                self.make_median("BM_Keep", 110.0, 3),
            ],
        )
        stdout = io.StringIO()
        # --benchmark_filter does not match the name of the aggregate
        # (BM_Keep_median); it matches its run_name (BM_Keep).
        self.run_main(
            [
                "--format=benchstat",
                "benchmarks",
                baseline,
                contender,
                "--benchmark_filter=BM_Keep$",
            ],
            stdout,
        )
        self.assertIn("BM_Keep", stdout.getvalue())
        self.assertNotIn("BM_Drop", stdout.getvalue())

    def test_create_parser_no_warnings(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            parser = create_parser()
            parsed = parser.parse_args(
                ["benchmarks", self.testInput0, self.testInput1]
            )
            del parsed
            gc.collect()
        relevant = [
            w
            for w in caught
            if issubclass(
                w.category, (PendingDeprecationWarning, ResourceWarning)
            )
        ]
        self.assertEqual(relevant, [])


class TestMainAndInputChecks(unittest.TestCase):
    def setUp(self):
        test_inputs = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), "gbench", "Inputs"
        )
        self.testInput0 = os.path.join(test_inputs, "test1_run1.json")
        self.testInput1 = os.path.join(test_inputs, "test1_run2.json")

    def _run_main_expecting_no_warnings(self, args):
        stdout = io.StringIO()
        argv = ["compare.py", "--no-color", *args]
        with (
            warnings.catch_warnings(record=True) as caught,
            patch.object(sys, "argv", argv),
            patch("sys.stdout", new=stdout),
        ):
            warnings.simplefilter("always")
            main()
            gc.collect()
        relevant = [
            w
            for w in caught
            if issubclass(
                w.category, (PendingDeprecationWarning, ResourceWarning)
            )
        ]
        self.assertEqual(relevant, [])
        return stdout.getvalue()

    def test_main_benchmarks_no_warnings(self):
        output = self._run_main_expecting_no_warnings(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertIn("Comparing", output)

    def test_main_filters_no_warnings(self):
        output = self._run_main_expecting_no_warnings(
            ["filters", self.testInput0, "BM_2xFaster", "BM_2xSlower"]
        )
        self.assertIn("Comparing BM_2xFaster to BM_2xSlower", output)

    def test_main_benchmarksfiltered_no_warnings(self):
        output = self._run_main_expecting_no_warnings(
            [
                "benchmarksfiltered",
                self.testInput0,
                "BM_2xFaster",
                self.testInput1,
                "BM_2xSlower",
            ]
        )
        self.assertIn("BM_2xFaster", output)
        self.assertIn("BM_2xSlower", output)

    def test_check_inputs_rejects_missing_contender_before_running(self):
        missing = os.path.join(
            os.path.dirname(self.testInput0), "nonexistent_benchmark.json"
        )
        stdout = io.StringIO()
        argv = [
            "compare.py",
            "--no-color",
            "benchmarks",
            self.testInput0,
            missing,
        ]
        with (
            patch.object(sys, "argv", argv),
            patch("sys.stdout", new=stdout),
            patch("gbench.util.run_or_load_benchmark") as mock_run,
            self.assertRaises(SystemExit) as err,
        ):
            main()
        self.assertEqual(err.exception.code, 1)
        self.assertIn("Invalid input file:", stdout.getvalue())
        mock_run.assert_not_called()

    def test_check_inputs_handles_oserror_cleanly(self):
        stdout = io.StringIO()
        with (
            patch("sys.stdout", new=stdout),
            patch(
                "gbench.util.check_input_file",
                side_effect=PermissionError("Permission denied"),
            ),
            self.assertRaises(SystemExit) as err,
        ):
            check_inputs(self.testInput0, self.testInput1, [])
        self.assertEqual(err.exception.code, 1)
        self.assertIn("Invalid input file:", stdout.getvalue())


if __name__ == "__main__":
    # unittest.main()
    main()

# vim: tabstop=4 expandtab shiftwidth=4 softtabstop=4
# kate: tab-width: 4; replace-tabs on; indent-width 4; tab-indents: off;
# kate: indent-mode python; remove-trailing-spaces modified;

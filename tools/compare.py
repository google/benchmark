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
import warnings
from argparse import ArgumentParser
from unittest.mock import patch

import gbench
from gbench import report, util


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
            " allocs/op, peak-mem(B)) with median ± 95%% CI, U-test p-values,"
            " and geomean. The 'benchstat' report ignores"
            " --display_aggregates_only. (default: 'default')"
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


def _get_output_lines(args, json1, json2, diff_report):
    if args.output_format == "benchstat":
        return gbench.report.print_benchstat_report(
            json1,
            json2,
            utest=args.utest,
            utest_alpha=args.utest_alpha,
            use_color=args.color,
        )
    return gbench.report.print_difference_report(
        diff_report,
        args.display_aggregates_only,
        args.utest,
        args.utest_alpha,
        args.color,
    )


def _use_utf8_output(stream):
    """
    Make the text stream write UTF-8, whatever its encoding is: the benchstat
    report has characters ('±' and the marks of its footnotes) that some
    encodings lack. A stream without reconfigure(), like io.StringIO, is left
    as it is.
    """
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")


def _parse_mode(parser, args):
    """
    Give the two tests to compare, the filter of each one, and the description
    of the comparison, as the mode of operation tells.
    """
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


def main():
    # Parse the command line flags
    parser = create_parser()
    args, unknown_args = parser.parse_known_args()
    # Everything that is printed for the benchstat format has one encoding.
    if args.output_format == "benchstat":
        _use_utf8_output(sys.stdout)
    if args.mode is None:
        parser.print_help()
        exit(1)
    assert not unknown_args
    benchmark_options = args.benchmark_options
    (
        test_baseline,
        test_contender,
        filter_baseline,
        filter_contender,
        description,
    ) = _parse_mode(parser, args)

    check_inputs(test_baseline, test_contender, benchmark_options)

    if args.display_aggregates_only and args.output_format == "benchstat":
        print(
            "WARNING: '--display_aggregates_only' has no effect on the "
            "'--format=benchstat' report"
        )

    if args.display_aggregates_only:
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

    # The benchstat report is made straight from the loaded results. The
    # difference report is only needed for the default output and for the
    # JSON dump.
    diff_report = None
    if args.output_format == "default" or args.dump_to_json is not None:
        diff_report = gbench.report.get_difference_report(
            json1, json2, args.utest
        )
    output_lines = _get_output_lines(args, json1, json2, diff_report)
    print(description)
    for ln in output_lines:
        print(ln)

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

    def parse_args(self, args, parser=None):
        """
        Parse the arguments. This opens the input files: they are closed once
        the test is over.
        """
        parsed = (parser or self.parser).parse_args(args)
        for name in ("test", "test_baseline", "test_contender"):
            for input_file in getattr(parsed, name, []):
                self.addCleanup(input_file.close)
        return parsed

    def test_benchmarks_basic(self):
        parsed = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_basic_without_utest(self):
        parsed = self.parse_args(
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
        parsed = self.parse_args(
            ["-a", "benchmarks", self.testInput0, self.testInput1]
        )
        self.assertTrue(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertFalse(parsed.benchmark_options)

    def test_benchmarks_basic_with_utest_alpha(self):
        parsed = self.parse_args(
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
        parsed = self.parse_args(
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
        parsed = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1, "d"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.benchmark_options, ["d"])

    def test_benchmarks_with_remainder_after_doubleminus(self):
        parsed = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1, "--", "e"]
        )
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "benchmarks")
        self.assertEqual(parsed.test_baseline[0], self.testInput0)
        self.assertEqual(parsed.test_contender[0], self.testInput1)
        self.assertEqual(parsed.benchmark_options, ["e"])

    def test_filters_basic(self):
        parsed = self.parse_args(["filters", self.testInput0, "c", "d"])
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "filters")
        self.assertEqual(parsed.test[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.filter_contender[0], "d")
        self.assertFalse(parsed.benchmark_options)

    def test_filters_with_remainder(self):
        parsed = self.parse_args(["filters", self.testInput0, "c", "d", "e"])
        self.assertFalse(parsed.display_aggregates_only)
        self.assertTrue(parsed.utest)
        self.assertEqual(parsed.mode, "filters")
        self.assertEqual(parsed.test[0], self.testInput0)
        self.assertEqual(parsed.filter_baseline[0], "c")
        self.assertEqual(parsed.filter_contender[0], "d")
        self.assertEqual(parsed.benchmark_options, ["e"])

    def test_filters_with_remainder_after_doubleminus(self):
        parsed = self.parse_args(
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
        parsed = self.parse_args(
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
        parsed = self.parse_args(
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
        parsed = self.parse_args(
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
        parsed = self.parse_args(
            ["--no-color", "benchmarks", self.testInput0, self.testInput1]
        )
        self.assertFalse(parsed.color)

    @patch.dict(os.environ, {"NO_COLOR": "1"})
    def test_benchmarks_color_default_no_color_env(self):
        parsed = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1], create_parser()
        )
        self.assertFalse(parsed.color)

    @patch.dict(os.environ, {}, clear=True)
    @patch("sys.stdout.isatty", return_value=False)
    def test_benchmarks_color_default_not_a_tty(self, mock_isatty):
        parsed = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1], create_parser()
        )
        self.assertFalse(parsed.color)

    @patch.dict(os.environ, {}, clear=True)
    @patch("compare.enable_virtual_terminal_processing", return_value=True)
    @patch("sys.stdout.isatty", return_value=True)
    def test_benchmarks_color_default_tty(self, mock_isatty, mock_vt):
        parsed = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1], create_parser()
        )
        self.assertTrue(parsed.color)

    def test_format_option(self):
        parsed_default = self.parse_args(
            ["benchmarks", self.testInput0, self.testInput1]
        )
        self.assertEqual(parsed_default.output_format, "default")

        parsed_explicit = self.parse_args(
            [
                "--format=default",
                "benchmarks",
                self.testInput0,
                self.testInput1,
            ]
        )
        self.assertEqual(parsed_explicit.output_format, "default")

        parsed_benchstat = self.parse_args(
            [
                "--format=benchstat",
                "benchmarks",
                self.testInput0,
                self.testInput1,
            ]
        )
        self.assertEqual(parsed_benchstat.output_format, "benchstat")

        parsed_space = self.parse_args(
            [
                "--format",
                "benchstat",
                "benchmarks",
                self.testInput0,
                self.testInput1,
            ]
        )
        self.assertEqual(parsed_space.output_format, "benchstat")

        with self.assertRaises(SystemExit):
            self.parse_args(
                [
                    "--format=invalid",
                    "benchmarks",
                    self.testInput0,
                    self.testInput1,
                ]
            )


class TestMain(unittest.TestCase):
    # The footnote of the lines that use a median aggregate.
    MEDIAN_FOOTNOTE = (
        "¹ At least one input has only the aggregates of this benchmark: its"
        " median",
        "  aggregate is used (no ±), and there is no U test.",
    )
    # The report of the two families of benchmarks of make_families().
    FAMILIES_REPORT = (
        "name                      cpu/op        cpu/op  vs base",
        "[BM_A vs. BM_B]/8        100.0ns       110.0ns   +10.00% (n=1)",
        "[BM_A vs. BM_B]/64  200.0ns ± 5%       150.0ns   -25.00% (n=2) ¹",
        "geomean                  141.4ns       128.5ns    -9.17%",
        *MEDIAN_FOOTNOTE,
        "",
        "name                     time/op       time/op  vs base",
        "[BM_A vs. BM_B]/8        100.0ns       110.0ns   +10.00% (n=1)",
        "[BM_A vs. BM_B]/64  200.0ns ± 5%       150.0ns   -25.00% (n=2) ¹",
        "geomean                  141.4ns       128.5ns    -9.17%",
        *MEDIAN_FOOTNOTE,
    )

    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tmp_dir = tmp_dir.name
        # The baseline has two repetitions of a benchmark. The contender only
        # has their median aggregate.
        self.baseline = self.write_results(
            "baseline.json",
            [self.make_run("BM_X", 90.0), self.make_run("BM_X", 110.0)],
        )
        self.contender = self.write_results(
            "contender.json", [self.make_median("BM_X", 110.0, 2)]
        )
        # The benchstat report of these inputs has characters that are not
        # ASCII: '±', and the mark of a footnote.
        self.expected_output = [
            f"Comparing {self.baseline} to {self.contender}",
            "name            cpu/op         cpu/op  vs base",
            "BM_X     100.0ns ± 10%        110.0ns   +10.00% (n=2) ¹",
            *self.MEDIAN_FOOTNOTE,
            "",
            "name           time/op        time/op  vs base",
            "BM_X     100.0ns ± 10%        110.0ns   +10.00% (n=2) ¹",
            *self.MEDIAN_FOOTNOTE,
        ]

    def make_run(self, name, time_ns):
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
        """
        Give the median aggregate of the repetitions of a benchmark.
        """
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

    def make_families(self):
        """
        Give the results of two families of benchmarks. The last benchmark of
        the second one only has the median aggregate.
        """
        family_a = [
            self.make_run("BM_A/8", 100.0),
            self.make_run("BM_A/64", 190.0),
            self.make_run("BM_A/64", 210.0),
        ]
        family_b = [
            self.make_run("BM_B/8", 110.0),
            self.make_median("BM_B/64", 150.0, 2),
        ]
        return family_a, family_b

    def write_results(self, filename, benchmarks):
        """
        Write a results file to the temporary directory, and give its name.
        """
        path = os.path.join(self.tmp_dir, filename)
        with open(path, "w") as f:
            json.dump({"benchmarks": benchmarks}, f)
        return path

    def make_cp1251_stdout(self):
        """
        Give a text stream with an encoding that lacks the marks of the
        footnotes, and the binary stream that it writes to.
        """
        raw = io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="cp1251", newline="\n")
        self.addCleanup(stdout.close)
        return stdout, raw

    def run_main(self, args, stdout):
        """
        Run main() with the arguments, and with 'stdout' as the standard
        output.
        """
        with (
            patch.object(sys, "argv", ["compare.py", "--no-color", *args]),
            contextlib.redirect_stdout(stdout),
            warnings.catch_warnings(),
        ):
            # main() leaves its input files open.
            warnings.simplefilter("ignore", ResourceWarning)
            main()

    def test_benchstat_output_is_utf8(self):
        stdout, raw = self.make_cp1251_stdout()
        self.run_main(
            ["--format=benchstat", "benchmarks", self.baseline, self.contender],
            stdout,
        )
        self.assertEqual(stdout.encoding, "utf-8")
        # The bytes are read before the text stream is closed.
        stdout.flush()
        self.assertEqual(
            raw.getvalue().decode("utf-8").split("\n"),
            [*self.expected_output, ""],
        )

    def test_benchstat_output_without_reconfigure(self):
        stdout = io.StringIO()
        self.assertFalse(hasattr(stdout, "reconfigure"))
        self.run_main(
            ["--format=benchstat", "benchmarks", self.baseline, self.contender],
            stdout,
        )
        self.assertEqual(
            stdout.getvalue().split("\n"), [*self.expected_output, ""]
        )

    def test_default_output_encoding_unchanged(self):
        stdout, raw = self.make_cp1251_stdout()
        self.run_main(["benchmarks", self.baseline, self.contender], stdout)
        self.assertEqual(stdout.encoding, "cp1251")
        stdout.flush()
        self.assertEqual(
            raw.getvalue().decode("cp1251").split("\n")[0],
            f"Comparing {self.baseline} to {self.contender}",
        )

    def test_benchstat_display_aggregates_only_warning(self):
        stdout = io.StringIO()
        self.run_main(
            [
                "-a",
                "--format=benchstat",
                "benchmarks",
                self.baseline,
                self.contender,
            ],
            stdout,
        )
        warning = (
            "WARNING: '--display_aggregates_only' has no effect on the"
            " '--format=benchstat' report"
        )
        self.assertEqual(
            stdout.getvalue().split("\n"),
            [warning, *self.expected_output, ""],
        )

    def test_benchstat_dump_to_json(self):
        # Both inputs have the repetitions of the benchmark here, so that the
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
        with open(dump, "rb") as f:
            dumped = f.read()
        self.assertTrue(dumped.isascii())
        json1, json2 = (
            util.sort_benchmark_results(util.load_benchmark_results(name, None))
            for name in (self.baseline, contender)
        )
        diff_report = report.get_difference_report(json1, json2, True)
        self.assertEqual(
            [entry["name"] for entry in diff_report],
            ["BM_X", "OVERALL_GEOMEAN"],
        )
        self.assertEqual(json.loads(dumped), diff_report)

    def test_benchstat_filters_mode(self):
        family_a, family_b = self.make_families()
        results = self.write_results("families.json", family_a + family_b)
        stdout = io.StringIO()
        self.run_main(
            ["--format=benchstat", "filters", results, "BM_A", "BM_B"], stdout
        )
        self.assertEqual(
            stdout.getvalue().split("\n"),
            [
                f"Comparing BM_A to BM_B (from {results})",
                *self.FAMILIES_REPORT,
                "",
            ],
        )

    def test_benchstat_benchmarksfiltered_mode(self):
        family_a, family_b = self.make_families()
        baseline = self.write_results("family_a.json", family_a)
        contender = self.write_results("family_b.json", family_b)
        stdout = io.StringIO()
        self.run_main(
            [
                "--format=benchstat",
                "benchmarksfiltered",
                baseline,
                "BM_A",
                contender,
                "BM_B",
            ],
            stdout,
        )
        self.assertEqual(
            stdout.getvalue().split("\n"),
            [
                f"Comparing BM_A (from {baseline}) to BM_B (from {contender})",
                *self.FAMILIES_REPORT,
                "",
            ],
        )

    def test_benchstat_benchmark_filter_on_results_files(self):
        baseline = self.write_results(
            "baseline_two.json",
            [
                self.make_run("BM_Drop", 50.0),
                self.make_median("BM_Keep", 100.0, 3),
            ],
        )
        contender = self.write_results(
            "contender_two.json",
            [
                self.make_run("BM_Drop", 60.0),
                self.make_median("BM_Keep", 110.0, 3),
            ],
        )
        stdout = io.StringIO()
        # The filter does not match the name of the aggregate, BM_Keep_median.
        # It matches its 'run_name', BM_Keep.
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
        self.assertEqual(
            stdout.getvalue().split("\n"),
            [
                f"Comparing {baseline} to {contender}",
                "name      cpu/op   cpu/op  vs base",
                "BM_Keep  100.0ns  110.0ns   +10.00% (n=3) ¹",
                *self.MEDIAN_FOOTNOTE,
                "",
                "name     time/op  time/op  vs base",
                "BM_Keep  100.0ns  110.0ns   +10.00% (n=3) ¹",
                *self.MEDIAN_FOOTNOTE,
                "",
            ],
        )

    def test_use_utf8_output(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1251")
        self.addCleanup(stream.close)
        _use_utf8_output(stream)
        # cp1251 lacks '¹': it could not be written before.
        stream.write("±¹")
        stream.flush()
        self.assertEqual(raw.getvalue(), b"\xc2\xb1\xc2\xb9")

        # A stream without reconfigure() is left alone.
        stream = io.StringIO()
        _use_utf8_output(stream)
        stream.write("±¹")
        self.assertEqual(stream.getvalue(), "±¹")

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

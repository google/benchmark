#undef NDEBUG
#include <cassert>
#include <cmath>
#include <cstdlib>
#include <string>
#include <utility>
#include <vector>

#include "benchmark/benchmark_api.h"
#include "benchmark/registration.h"
#include "benchmark/state.h"
#include "benchmark/statistics.h"
#include "benchmark/types.h"
#include "benchmark/utils.h"
#include "output_test.h"

namespace {

#define ADD_COMPLEXITY_CASES(...) \
  const int CONCAT(dummy, __LINE__) = AddComplexityTest(__VA_ARGS__)

int AddComplexityTest(
    const std::string& test_name, const std::string& big_o_test_name,
    const std::string& rms_test_name, const std::string& big_o,
    int family_index, const std::string& time_unit,
    const std::string& real_coefficient,
    const std::string& big_o_coefficient = "[0-9]+([.][0-9]+)?e[+-]?[0-9]+") {
  SetSubstitutions(
      {{"%name", test_name},
       {"%bigo_name", big_o_test_name},
       {"%rms_name", rms_test_name},
       {"%bigo_real_str", "[ ]*" + big_o_coefficient + " " + big_o},
       {"%bigo_cpu_str", "[ ]*[0-9]+([.][0-9]+)?e[+-]?[0-9]+ " + big_o},
       {"%bigo", big_o},
       {"%rms", "[ ]*[0-9]+ %"},
       {"%unit", time_unit}});
  AddCases(
      TC_ConsoleOut,
      {{"^%bigo_name %bigo_real_str %bigo_cpu_str[ ]*$"},
       {"^%bigo_name", MR_Not},  // Assert we we didn't only matched a name.
       {"^%rms_name %rms %rms[ ]*$", MR_Next}});
  AddCases(
      TC_JSONOut,
      {{"\"name\": \"%bigo_name\",$"},
       {"\"family_index\": " + std::to_string(family_index) + ",$", MR_Next},
       {"\"per_family_instance_index\": 0,$", MR_Next},
       {"\"run_name\": \"%name\",$", MR_Next},
       {"\"run_type\": \"aggregate\",$", MR_Next},
       {"\"repetitions\": %int,$", MR_Next},
       {"\"threads\": 1,$", MR_Next},
       {"\"aggregate_name\": \"BigO\",$", MR_Next},
       {"\"aggregate_unit\": \"time\",$", MR_Next},
       {"\"cpu_coefficient\": %float,$", MR_Next},
       {"\"real_coefficient\": " + real_coefficient + ",$", MR_Next},
       {"\"big_o\": \"%bigo\",$", MR_Next},
       {"\"time_unit\": \"%unit\"$", MR_Next},
       {"}", MR_Next},
       {"\"name\": \"%rms_name\",$"},
       {"\"family_index\": " + std::to_string(family_index) + ",$", MR_Next},
       {"\"per_family_instance_index\": 0,$", MR_Next},
       {"\"run_name\": \"%name\",$", MR_Next},
       {"\"run_type\": \"aggregate\",$", MR_Next},
       {"\"repetitions\": %int,$", MR_Next},
       {"\"threads\": 1,$", MR_Next},
       {"\"aggregate_name\": \"RMS\",$", MR_Next},
       {"\"aggregate_unit\": \"percentage\",$", MR_Next},
       {"\"rms\": %float$", MR_Next},
       {"}", MR_Next}});
  AddCases(TC_CSVOut, {{"^\"%bigo_name\",,%float,%float,%bigo,,,,,$"},
                       {"^\"%bigo_name\"", MR_Not},
                       {"^\"%rms_name\",,%float,%float,,,,,,$", MR_Next}});
  return 0;
}

// ========================================================================= //
// --------------------------- Testing BigO O(1) --------------------------- //
// ========================================================================= //

void BM_Complexity_O1(benchmark::State& state) {
  for (auto _ : state) {
    // This test requires a non-zero CPU time to avoid divide-by-zero
    benchmark::DoNotOptimize(state.iterations());
    double tmp = static_cast<double>(state.iterations());
    benchmark::DoNotOptimize(tmp);
    for (benchmark::IterationCount i = 0; i < state.iterations(); ++i) {
      benchmark::DoNotOptimize(state.iterations());
      tmp *= static_cast<double>(state.iterations());
      benchmark::DoNotOptimize(tmp);
    }

    // always 1ns per iteration
    state.SetIterationTime(42 * 1e-9);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_O1)
    ->Range(1, 1 << 18)
    ->UseManualTime()
    ->Complexity(benchmark::o1);
BENCHMARK(BM_Complexity_O1)->Range(1, 1 << 18)->UseManualTime()->Complexity();
BENCHMARK(BM_Complexity_O1)
    ->Range(1, 1 << 18)
    ->UseManualTime()
    ->Complexity([](benchmark::ComplexityN) { return 1.0; });

constexpr char one_test_name[] = "BM_Complexity_O1/manual_time";
constexpr char big_o_1_test_name[] = "BM_Complexity_O1/manual_time_BigO";
constexpr char rms_o_1_test_name[] = "BM_Complexity_O1/manual_time_RMS";
constexpr char enum_auto_big_o_1[] = "\\([0-9]+\\)";
constexpr char lambda_big_o_1[] = "f\\(N\\)";

// Add enum tests
ADD_COMPLEXITY_CASES(one_test_name, big_o_1_test_name, rms_o_1_test_name,
                     enum_auto_big_o_1, /*family_index=*/0, "ns", "%float");

// Add auto tests
ADD_COMPLEXITY_CASES(one_test_name, big_o_1_test_name, rms_o_1_test_name,
                     enum_auto_big_o_1, /*family_index=*/1, "ns", "%float");

// Add lambda tests
ADD_COMPLEXITY_CASES(one_test_name, big_o_1_test_name, rms_o_1_test_name,
                     lambda_big_o_1, /*family_index=*/2, "ns", "%float");

// ========================================================================= //
// --------------------------- Testing BigO O(N) --------------------------- //
// ========================================================================= //

void BM_Complexity_O_N(benchmark::State& state) {
  for (auto _ : state) {
    // This test requires a non-zero CPU time to avoid divide-by-zero
    benchmark::DoNotOptimize(state.iterations());
    double tmp = static_cast<double>(state.iterations());
    benchmark::DoNotOptimize(tmp);
    for (benchmark::IterationCount i = 0; i < state.iterations(); ++i) {
      benchmark::DoNotOptimize(state.iterations());
      tmp *= static_cast<double>(state.iterations());
      benchmark::DoNotOptimize(tmp);
    }

    // 1ns per iteration per entry
    state.SetIterationTime(static_cast<double>(state.range(0)) * 42 * 1e-9);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_O_N)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1 << 20)
    ->UseManualTime()
    ->Complexity(benchmark::oN);
BENCHMARK(BM_Complexity_O_N)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1 << 20)
    ->UseManualTime()
    ->Complexity();
BENCHMARK(BM_Complexity_O_N)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1 << 20)
    ->UseManualTime()
    ->Complexity([](benchmark::ComplexityN n) -> double {
      return static_cast<double>(n);
    });

constexpr char n_test_name[] = "BM_Complexity_O_N/manual_time";
constexpr char big_o_n_test_name[] = "BM_Complexity_O_N/manual_time_BigO";
constexpr char rms_o_n_test_name[] = "BM_Complexity_O_N/manual_time_RMS";
constexpr char enum_auto_big_o_n[] = "N";
constexpr char lambda_big_o_n[] = "f\\(N\\)";

// Add enum tests
ADD_COMPLEXITY_CASES(n_test_name, big_o_n_test_name, rms_o_n_test_name,
                     enum_auto_big_o_n, /*family_index=*/3, "ns", "%float");

// Add auto tests
ADD_COMPLEXITY_CASES(n_test_name, big_o_n_test_name, rms_o_n_test_name,
                     enum_auto_big_o_n, /*family_index=*/4, "ns", "%float");

// Add lambda tests
ADD_COMPLEXITY_CASES(n_test_name, big_o_n_test_name, rms_o_n_test_name,
                     lambda_big_o_n, /*family_index=*/5, "ns", "%float");

// ========================================================================= //
// ------------------------- Testing BigO O(NlgN) ------------------------- //
// ========================================================================= //

const double kLog2E = 1.44269504088896340736;
void BM_Complexity_O_N_log_N(benchmark::State& state) {
  for (auto _ : state) {
    // This test requires a non-zero CPU time to avoid divide-by-zero
    benchmark::DoNotOptimize(state.iterations());
    double tmp = static_cast<double>(state.iterations());
    benchmark::DoNotOptimize(tmp);
    for (benchmark::IterationCount i = 0; i < state.iterations(); ++i) {
      benchmark::DoNotOptimize(state.iterations());
      tmp *= static_cast<double>(state.iterations());
      benchmark::DoNotOptimize(tmp);
    }

    state.SetIterationTime(static_cast<double>(state.range(0)) * kLog2E *
                           std::log(state.range(0)) * 42 * 1e-9);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_O_N_log_N)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1U << 24)
    ->UseManualTime()
    ->Complexity(benchmark::oNLogN);
BENCHMARK(BM_Complexity_O_N_log_N)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1U << 24)
    ->UseManualTime()
    ->Complexity();
BENCHMARK(BM_Complexity_O_N_log_N)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1U << 24)
    ->UseManualTime()
    ->Complexity([](benchmark::ComplexityN n) {
      return kLog2E * static_cast<double>(n) * std::log(static_cast<double>(n));
    });

constexpr char n_lg_n_test_name[] = "BM_Complexity_O_N_log_N/manual_time";
constexpr char big_o_n_lg_n_test_name[] =
    "BM_Complexity_O_N_log_N/manual_time_BigO";
constexpr char rms_o_n_lg_n_test_name[] =
    "BM_Complexity_O_N_log_N/manual_time_RMS";
constexpr char enum_auto_big_o_n_lg_n[] = "NlgN";
constexpr char lambda_big_o_n_lg_n[] = "f\\(N\\)";

// Add enum tests
ADD_COMPLEXITY_CASES(n_lg_n_test_name, big_o_n_lg_n_test_name,
                     rms_o_n_lg_n_test_name, enum_auto_big_o_n_lg_n,
                     /*family_index=*/6, "ns", "%float");

// NOTE: auto big-o is wron.g
ADD_COMPLEXITY_CASES(n_lg_n_test_name, big_o_n_lg_n_test_name,
                     rms_o_n_lg_n_test_name, enum_auto_big_o_n_lg_n,
                     /*family_index=*/7, "ns", "%float");

//// Add lambda tests
ADD_COMPLEXITY_CASES(n_lg_n_test_name, big_o_n_lg_n_test_name,
                     rms_o_n_lg_n_test_name, lambda_big_o_n_lg_n,
                     /*family_index=*/8, "ns", "%float");

// ========================================================================= //
// -------- Testing formatting of Complexity with captured args ------------ //
// ========================================================================= //

void BM_ComplexityCaptureArgs(benchmark::State& state, int n) {
  for (auto _ : state) {
    // This test requires a non-zero CPU time to avoid divide-by-zero
    benchmark::DoNotOptimize(state.iterations());
    double tmp = static_cast<double>(state.iterations());
    benchmark::DoNotOptimize(tmp);
    for (benchmark::IterationCount i = 0; i < state.iterations(); ++i) {
      benchmark::DoNotOptimize(state.iterations());
      tmp *= static_cast<double>(state.iterations());
      benchmark::DoNotOptimize(tmp);
    }

    state.SetIterationTime(static_cast<double>(state.range(0)) * 42 * 1e-9);
  }
  state.SetComplexityN(n);
}

BENCHMARK_CAPTURE(BM_ComplexityCaptureArgs, capture_test, 100)
    ->UseManualTime()
    ->Complexity(benchmark::oN)
    ->Ranges({{1, 2}, {3, 4}});

const std::string complexity_capture_name =
    "BM_ComplexityCaptureArgs/capture_test/manual_time";

ADD_COMPLEXITY_CASES(complexity_capture_name, complexity_capture_name + "_BigO",
                     complexity_capture_name + "_RMS", "N",
                     /*family_index=*/9, "ns", "%float");

// ========================================================================= //
// ------------------- Testing BigO with a declared unit ------------------- //
// ========================================================================= //

void BM_Complexity_O_N_ms(benchmark::State& state) {
  for (auto _ : state) {
    // 1us per iteration per entry, the 2048 size 50% slower so the RMS is
    // above zero, reported in milliseconds
    const double skew = (state.range(0) & (1 << 11)) ? 1.5 : 1.0;
    state.SetIterationTime(static_cast<double>(state.range(0)) * 1e-6 * skew);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_O_N_ms)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1 << 16)
    ->UseManualTime()
    ->Unit(benchmark::kMillisecond)
    ->Complexity(benchmark::oN);

constexpr char n_ms_test_name[] = "BM_Complexity_O_N_ms/manual_time";
constexpr char big_o_n_ms_test_name[] = "BM_Complexity_O_N_ms/manual_time_BigO";
constexpr char rms_o_n_ms_test_name[] = "BM_Complexity_O_N_ms/manual_time_RMS";

ADD_COMPLEXITY_CASES(n_ms_test_name, big_o_n_ms_test_name, rms_o_n_ms_test_name,
                     enum_auto_big_o_n, /*family_index=*/10, "ms",
                     "1\\.[0-9]+e-03", "1(\\.[0-9]+)?e-3");

void BM_Complexity_O1_ZeroTime(benchmark::State& state) {
  for (auto _ : state) {
    state.SetIterationTime(0.0);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_O1_ZeroTime)
    ->Range(1, 2)
    ->UseManualTime()
    ->Complexity(benchmark::o1);
BENCHMARK(BM_Complexity_O1_ZeroTime)
    ->Range(1, 2)
    ->UseManualTime()
    ->Complexity();
BENCHMARK(BM_Complexity_O1_ZeroTime)
    ->Range(1, 2)
    ->UseManualTime()
    ->Complexity([](benchmark::ComplexityN) { return 1.0; });

constexpr char one_test_name_zero_time[] =
    "BM_Complexity_O1_ZeroTime/manual_time";
constexpr char big_o_1_test_name_zero_time[] =
    "BM_Complexity_O1_ZeroTime/manual_time_BigO";
constexpr char rms_o_1_test_name_zero_time[] =
    "BM_Complexity_O1_ZeroTime/manual_time_RMS";

ADD_COMPLEXITY_CASES(one_test_name_zero_time, big_o_1_test_name_zero_time,
                     rms_o_1_test_name_zero_time, enum_auto_big_o_1, 11, "ns",
                     "%float");
ADD_COMPLEXITY_CASES(one_test_name_zero_time, big_o_1_test_name_zero_time,
                     rms_o_1_test_name_zero_time, enum_auto_big_o_1, 12, "ns",
                     "%float");
ADD_COMPLEXITY_CASES(one_test_name_zero_time, big_o_1_test_name_zero_time,
                     rms_o_1_test_name_zero_time, lambda_big_o_1, 13, "ns",
                     "%float");

// ========================================================================= //
// ------------------- Testing BigO with range including 0 ----------------- //
// ========================================================================= //

void BM_Complexity_Zero_Range(benchmark::State& state) {
  for (auto _ : state) {
    // This test requires a non-zero CPU time to avoid divide-by-zero
    benchmark::DoNotOptimize(state.iterations());
    double tmp = static_cast<double>(state.iterations());
    benchmark::DoNotOptimize(tmp);
    for (benchmark::IterationCount i = 0; i < state.iterations(); ++i) {
      benchmark::DoNotOptimize(state.iterations());
      tmp *= static_cast<double>(state.iterations());
      benchmark::DoNotOptimize(tmp);
    }

    state.SetIterationTime(static_cast<double>(state.range(0)) * 42 * 1e-9);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_Zero_Range)
    ->Range(0, 1 << 10)
    ->UseManualTime()
    ->Complexity(benchmark::oN);
BENCHMARK(BM_Complexity_Zero_Range)
    ->Range(0, 1 << 10)
    ->UseManualTime()
    ->Complexity();
BENCHMARK(BM_Complexity_Zero_Range)
    ->Range(0, 1 << 10)
    ->UseManualTime()
    ->Complexity([](benchmark::ComplexityN n) -> double {
      return static_cast<double>(n);
    });
BENCHMARK(BM_Complexity_Zero_Range)
    ->Range(0, 1)
    ->UseManualTime()
    ->Complexity(benchmark::oLogN);

constexpr char zero_range_test_name[] = "BM_Complexity_Zero_Range/manual_time";
constexpr char big_o_zero_range_test_name[] =
    "BM_Complexity_Zero_Range/manual_time_BigO";
constexpr char rms_zero_range_test_name[] =
    "BM_Complexity_Zero_Range/manual_time_RMS";
constexpr char enum_auto_big_o_log_n[] = "lgN";

ADD_COMPLEXITY_CASES(zero_range_test_name, big_o_zero_range_test_name,
                     rms_zero_range_test_name, enum_auto_big_o_n, 14, "ns",
                     "%float");
ADD_COMPLEXITY_CASES(zero_range_test_name, big_o_zero_range_test_name,
                     rms_zero_range_test_name, enum_auto_big_o_n, 15, "ns",
                     "%float");
ADD_COMPLEXITY_CASES(zero_range_test_name, big_o_zero_range_test_name,
                     rms_zero_range_test_name, lambda_big_o_n, 16, "ns",
                     "%float");
ADD_COMPLEXITY_CASES(zero_range_test_name, big_o_zero_range_test_name,
                     rms_zero_range_test_name, enum_auto_big_o_log_n, 17, "ns",
                     "%float");

// ========================================================================= //
// ------------ Testing BigO with small (< 0.01) NlgN coefficient ---------- //
// ========================================================================= //

void BM_Complexity_O_N_log_N_Small(benchmark::State& state) {
  for (auto _ : state) {
    state.SetIterationTime(static_cast<double>(state.range(0)) * kLog2E *
                           std::log(state.range(0)) * 0.0015 * 1e-9);
  }
  state.SetComplexityN(state.range(0));
}
BENCHMARK(BM_Complexity_O_N_log_N_Small)
    ->RangeMultiplier(2)
    ->Range(1 << 10, 1U << 24)
    ->UseManualTime()
    ->Complexity(benchmark::oNLogN);

constexpr char n_lg_n_small_test_name[] =
    "BM_Complexity_O_N_log_N_Small/manual_time";
constexpr char big_o_n_lg_n_small_test_name[] =
    "BM_Complexity_O_N_log_N_Small/manual_time_BigO";
constexpr char rms_o_n_lg_n_small_test_name[] =
    "BM_Complexity_O_N_log_N_Small/manual_time_RMS";

ADD_COMPLEXITY_CASES(n_lg_n_small_test_name, big_o_n_lg_n_small_test_name,
                     rms_o_n_lg_n_small_test_name, enum_auto_big_o_n_lg_n,
                     /*family_index=*/18, "ns", "1\\.[45][0-9]*e-03",
                     "1\\.[45][0-9]*e-3");

// The arguments give N and an exact manual duration in microseconds.
void BM_Offset(benchmark::State& state) {
  for (auto _ : state) {
    state.SetIterationTime(static_cast<double>(state.range(1)) * 1e-6);
  }
  state.SetComplexityN(state.range(0));
}

BENCHMARK(BM_Offset)
    ->Name("BM_OffsetAuto")
    ->Args({0, 5})
    ->Args({1, 7})
    ->Args({3, 11})
    ->Args({7, 19})
    ->Iterations(1)
    ->UseManualTime()
    ->Unit(benchmark::kMicrosecond)
    ->ComplexityWithOffset();
BENCHMARK(BM_Offset)
    ->Name("BM_OffsetCustom")
    ->Args({1, 1})
    ->Args({2, 7})
    ->Args({4, 31})
    ->Iterations(1)
    ->UseManualTime()
    ->Unit(benchmark::kMicrosecond)
    ->ComplexityWithOffset([](benchmark::ComplexityN n) {
      return static_cast<double>(n * n);
    });
BENCHMARK(BM_Offset)
    ->Name("BM_OffsetConstantN")
    ->Args({4, 6})
    ->Args({4, 14})
    ->Iterations(1)
    ->UseManualTime()
    ->Unit(benchmark::kMicrosecond)
    ->ComplexityWithOffset(benchmark::oN);
BENCHMARK(BM_Offset)
    ->Name("BM_OffsetReset")
    ->Args({1, 7})
    ->Args({2, 9})
    ->Iterations(1)
    ->UseManualTime()
    ->Unit(benchmark::kMicrosecond)
    ->ComplexityWithOffset(benchmark::oN)
    ->Complexity(benchmark::oN);
BENCHMARK(BM_Offset)
    ->Name("BM_UserOffsetStat")
    ->Args({1, 5})
    ->Iterations(1)
    ->Repetitions(2)
    ->UseManualTime()
    ->Unit(benchmark::kMicrosecond)
    ->ComputeStatistics("Offset",
                        [](const std::vector<double>& v) { return v.front(); });

int CheckOffsetFit(const std::string& benchmark_name, const std::string& curve,
                   double slope, double offset, int rms_percent) {
  const std::string name = benchmark_name + "/iterations:1/manual_time";
  const std::string coefficient =
      "[ ]+-?[0-9]+([.][0-9]+)?e[+-]?[0-9]+ " + curve;
  AddCases(TC_ConsoleOut,
           {{"^" + name + "_BigO" + coefficient + coefficient + "[ ]*$"},
            {"^" + name + "_Offset[ ]+%float us[ ]+%float us[ ]*$", MR_Next},
            {"^" + name + "_RMS[ ]+" + std::to_string(rms_percent) +
                 " %[ ]+[0-9]+ %[ ]*$",
             MR_Next}});
  AddCases(TC_CSVOut,
           {{"^\"" + name + "_BigO\",,-?%float,-?%float," + curve + ",,,,,$"},
            {"^\"" + name + "_Offset\",,%float,%float,us,,,,,$", MR_Next},
            {"^\"" + name + "_RMS\",,%float,%float,,,,,,$", MR_Next}});
  for (const auto& value :
       {std::make_pair("_BigO", slope), std::make_pair("_Offset", offset)}) {
    const double expected = value.second;
    AddChecker(name + value.first + "$", [expected](const Results& result) {
      // CSV reports six significant digits.
      assert(std::abs(result.GetAs<double>("real_time") - expected) < 1e-5);
    });
  }
  return 0;
}

const int auto_offset = CheckOffsetFit("BM_OffsetAuto", "N", 2, 5, 0);
// The unconstrained fit is 2*N^2 - 1. At zero offset the slope is 25/13.
const int custom_offset =
    CheckOffsetFit("BM_OffsetCustom", lambda_big_o_n, 25.0 / 13.0, 0, 5);
// Equal curve values identify only the mean duration. RMSE / mean = 4 / 10.
const int constant_n_offset =
    CheckOffsetFit("BM_OffsetConstantN", "N", 0, 10, 40);

ADD_CASES(TC_JSONOut,
          {{"\"name\": \"BM_OffsetAuto/iterations:1/manual_time_Offset\",$"},
           {"\"aggregate_name\": \"Offset\",$"},
           {"\"aggregate_unit\": \"time\",$", MR_Next},
           {"\"real_time\": %float,$", MR_Next},
           {"\"cpu_time\": %float,$", MR_Next},
           {"\"time_unit\": \"us\"$", MR_Next}});

// For 2*N + 5, switching back to Complexity() gives slope 5 and RMS 19.76%.
ADD_CASES(
    TC_ConsoleOut,
    {{"^BM_OffsetReset/iterations:1/manual_time_BigO"
      "[ ]+-?[0-9]+([.][0-9]+)?e[+-]?[0-9]+ N"
      "[ ]+-?[0-9]+([.][0-9]+)?e[+-]?[0-9]+ N[ ]*$"},
     {"^BM_OffsetReset/iterations:1/manual_time_RMS[ ]+20 %[ ]+[0-9]+ %[ ]*$",
      MR_Next}});
ADD_CASES(
    TC_CSVOut,
    {{"^\"BM_OffsetReset/iterations:1/"
      "manual_time_BigO\",,5([.]0+)?,%float,N,,,,,$"},
     {"^\"BM_OffsetReset/iterations:1/manual_time_RMS\",,%float,%float,,,,,,$",
      MR_Next}});

// A user statistic named "Offset" is not a complexity report and keeps its
// iteration count across console, CSV, and JSON output.
ADD_CASES(TC_ConsoleOut,
          {{"^BM_UserOffsetStat/1/5/iterations:1/repeats:2/manual_time_Offset[ "
            "]+%float us[ ]+%float us[ ]+2$"}});
ADD_CASES(TC_CSVOut, {{"^\"BM_UserOffsetStat/1/5/iterations:1/repeats:2/"
                       "manual_time_Offset\",2,%float,%float,us,,,,,$"}});
ADD_CASES(
    TC_JSONOut,
    {{"\"name\": "
      "\"BM_UserOffsetStat/1/5/iterations:1/repeats:2/manual_time_Offset\",$"},
     {"\"family_index\": [0-9]+,$", MR_Next},
     {"\"per_family_instance_index\": 0,$", MR_Next},
     {"\"run_name\": "
      "\"BM_UserOffsetStat/1/5/iterations:1/repeats:2/manual_time\",$",
      MR_Next},
     {"\"run_type\": \"aggregate\",$", MR_Next},
     {"\"repetitions\": 2,$", MR_Next},
     {"\"threads\": 1,$", MR_Next},
     {"\"aggregate_name\": \"Offset\",$", MR_Next},
     {"\"aggregate_unit\": \"time\",$", MR_Next},
     {"\"iterations\": 2,$", MR_Next}});

}  // end namespace

// ========================================================================= //
// --------------------------- TEST CASES END ------------------------------ //
// ========================================================================= //

int main(int argc, char* argv[]) {
  benchmark::MaybeReenterWithoutASLR(argc, argv);
  RunOutputTests(argc, argv);
}

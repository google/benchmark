#undef NDEBUG
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <vector>

#include "../src/check.h"
#include "../src/complexity.h"
#include "benchmark/reporter.h"
#include "benchmark/statistics.h"
#include "benchmark/types.h"

namespace {

using Run = benchmark::BenchmarkReporter::Run;
using Sizes = std::array<benchmark::ComplexityN, 3>;
using Times = std::array<double, 3>;

struct Fit {
  double coefficient;
  double offset;
  double rms;
};

void CheckAggregate(const Run& run, const char* name, double wall, double cpu) {
  BM_CHECK_EQ(run.aggregate_name, name);
  BM_CHECK_FLOAT_EQ(run.GetAdjustedRealTime(), wall, 1e-12)
      << name << " wall: expected " << wall << ", got "
      << run.GetAdjustedRealTime();
  BM_CHECK_FLOAT_EQ(run.GetAdjustedCPUTime(), cpu, 1e-12)
      << name << " CPU: expected " << cpu << ", got "
      << run.GetAdjustedCPUTime();
}

std::vector<Run> MakeReports(benchmark::BigO curve, const Sizes& sizes,
                             const Times& wall, const Times& cpu) {
  std::vector<Run> reports(sizes.size());
  for (std::size_t i = 0; i < reports.size(); ++i) {
    Run& run = reports[i];
    run.family_index = 0;
    run.per_family_instance_index = static_cast<std::int64_t>(i);
    run.repetition_index = 0;
    run.repetitions = 1;
    run.iterations = 1;
    run.time_unit = benchmark::kSecond;
    run.complexity = curve;
    run.complexity_n = benchmark::OptionalComplexityN(sizes[i]);
    run.real_accumulated_time = wall[i];
    run.cpu_accumulated_time = cpu[i];
  }
  return reports;
}

void CheckClockFits(benchmark::BigO curve, const Sizes& sizes,
                    const Times& wall, const Times& cpu, Fit expected_wall,
                    Fit expected_cpu) {
  const auto reports = MakeReports(curve, sizes, wall, cpu);
  const auto fit = benchmark::ComputeBigO(
      reports, benchmark::internal::ComplexityOffsetMode::kFitNonNegative);
  BM_CHECK_EQ(fit.size(), 3u);
  BM_CHECK(benchmark::IsComplexityReport(fit[0]));
  BM_CHECK(benchmark::IsComplexityReport(fit[1]));
  BM_CHECK(benchmark::IsComplexityReport(fit[2]));
  CheckAggregate(fit[0], "BigO", expected_wall.coefficient,
                 expected_cpu.coefficient);
  CheckAggregate(fit[1], "Offset", expected_wall.offset, expected_cpu.offset);
  CheckAggregate(fit[2], "RMS", expected_wall.rms, expected_cpu.rms);
}

void CheckFixedZeroMatchesConstrainedOffset() {
  const Sizes sizes = {1, 2, 4};
  // Negative unconstrained intercept (2*x - 1) and zero intercept (2*x).
  for (const Times& times : {Times{1, 7, 31}, Times{2, 8, 32}}) {
    const auto reports = MakeReports(benchmark::oNSquared, sizes, times, times);
    const auto fixed = benchmark::ComputeBigO(
        reports, benchmark::internal::ComplexityOffsetMode::kFixedZero);
    const auto fitted = benchmark::ComputeBigO(
        reports, benchmark::internal::ComplexityOffsetMode::kFitNonNegative);
    BM_CHECK_EQ(fixed.size(), 2u);
    BM_CHECK_EQ(fitted.size(), 3u);
    CheckAggregate(fitted[0], "BigO", fixed[0].GetAdjustedRealTime(),
                   fixed[0].GetAdjustedCPUTime());
    CheckAggregate(fitted[1], "Offset", 0.0, 0.0);
    CheckAggregate(fitted[2], "RMS", fixed[1].GetAdjustedRealTime(),
                   fixed[1].GetAdjustedCPUTime());
  }
}

void CheckIndependentClocks() {
  // For x = N^2 = {1, 4, 16}, these times are exactly 2*x + 5.
  const Sizes sizes = {1, 2, 4};
  const Times positive = {7, 13, 37};
  const Fit positive_fit = {2, 5, 0};

  // These times are 2*x - 1. At zero offset, sum(x*y)/sum(x*x) = 25/13.
  // The residuals are {-12, -9, 3}/13 and the mean time is 13.
  const Times constrained = {1, 7, 31};
  const Fit constrained_fit = {25.0 / 13.0, 0, std::sqrt(78.0) / 169.0};

  CheckClockFits(benchmark::oNSquared, sizes, constrained, positive,
                 constrained_fit, positive_fit);
  CheckClockFits(benchmark::oNSquared, sizes, positive, constrained,
                 positive_fit, constrained_fit);
}

void CheckNoisyPositiveFit() {
  // For N = {1, 2, 3}, best line for {10, 11, 18} is 4*N + 5 with residuals
  // {+1, -2, +1}, RMSE = sqrt(2), and mean time = 13.
  const Sizes sizes = {1, 2, 3};
  const Times times = {10, 11, 18};
  const Fit expected = {4, 5, std::sqrt(2.0) / 13.0};
  CheckClockFits(benchmark::oN, sizes, times, times, expected, expected);
}

void CheckLargeNearbySizes() {
  constexpr auto first = benchmark::ComplexityN{1} << 50;
  const Sizes sizes = {first, first + 1, first + 4};
  Times times;
  for (std::size_t i = 0; i < sizes.size(); ++i) {
    times[i] = static_cast<double>(3 * sizes[i] + 5);
  }
  // All samples are exactly representable. Rounding the raw mean of N loses
  // enough precision to change the slope and hence the extrapolated offset.
  const Fit expected = {3, 5, 0};
  CheckClockFits(benchmark::oN, sizes, times, times, expected, expected);
}

}  // namespace

int main() {
  CheckIndependentClocks();
  CheckFixedZeroMatchesConstrainedOffset();
  CheckNoisyPositiveFit();
  CheckLargeNearbySizes();
}

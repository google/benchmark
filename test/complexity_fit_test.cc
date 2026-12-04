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

void CheckClockFits(const Times& wall, const Times& cpu, Fit expected_wall,
                    Fit expected_cpu) {
  constexpr std::array<benchmark::ComplexityN, 3> sizes = {1, 2, 4};
  std::vector<Run> reports(sizes.size());
  for (std::size_t i = 0; i < reports.size(); ++i) {
    Run& run = reports[i];
    run.family_index = 0;
    run.per_family_instance_index = static_cast<std::int64_t>(i);
    run.repetition_index = 0;
    run.repetitions = 1;
    run.iterations = 1;
    run.time_unit = benchmark::kSecond;
    run.complexity = benchmark::oNSquared;
    run.complexity_n = benchmark::OptionalComplexityN(sizes[i]);
    run.complexity_with_offset = true;
    run.real_accumulated_time = wall[i];
    run.cpu_accumulated_time = cpu[i];
  }

  const auto fit = benchmark::ComputeBigO(reports);
  BM_CHECK_EQ(fit.size(), 3u);
  CheckAggregate(fit[0], "BigO", expected_wall.coefficient,
                 expected_cpu.coefficient);
  CheckAggregate(fit[1], "Offset", expected_wall.offset, expected_cpu.offset);
  CheckAggregate(fit[2], "RMS", expected_wall.rms, expected_cpu.rms);
}

}  // namespace

int main() {
  // For x = N^2 = {1, 4, 16}, these times are exactly 2*x + 5.
  const Times positive = {7, 13, 37};
  const Fit positive_fit = {2, 5, 0};

  // These times are 2*x - 1. At zero offset, sum(x*y)/sum(x*x) = 25/13.
  // The residuals are {-12, -9, 3}/13 and the mean time is 13.
  const Times constrained = {1, 7, 31};
  const Fit constrained_fit = {25.0 / 13.0, 0, std::sqrt(78.0) / 169.0};

  CheckClockFits(constrained, positive, constrained_fit, positive_fit);
  CheckClockFits(positive, constrained, positive_fit, constrained_fit);
}

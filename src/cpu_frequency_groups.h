#ifndef BENCHMARK_SRC_CPU_FREQUENCY_GROUPS_H_
#define BENCHMARK_SRC_CPU_FREQUENCY_GROUPS_H_

#include <functional>
#include <iosfwd>

#include "benchmark/sysinfo.h"

namespace benchmark {
namespace internal {

// Read each Linux online CPU's maximum frequency in kHz and group equal values.
BENCHMARK_EXPORT std::vector<CPUInfo::FrequencyGroup> GetCPUFrequencyGroups(
    std::istream& online, int num_cpus,
    const std::function<int64_t(int)>& read_max_khz);

}  // namespace internal
}  // namespace benchmark

#endif  // BENCHMARK_SRC_CPU_FREQUENCY_GROUPS_H_

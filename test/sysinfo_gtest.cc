#include <locale>
#include <sstream>
#include <vector>

#include "../src/cpu_frequency_groups.h"
#include "gtest/gtest.h"

namespace {

using benchmark::internal::GetCPUFrequencyGroups;

TEST(CPUFrequencyGroupsTest, BigLittle) {
  std::istringstream online("0-5\n");
  const auto groups = GetCPUFrequencyGroups(
      online, 6, [](int cpu) { return cpu < 4 ? 1512000 : 2016000; });

  ASSERT_EQ(2u, groups.size());
  EXPECT_EQ(2, groups[0].num_cpus);
  EXPECT_EQ(2016000, groups[0].max_khz);
  EXPECT_EQ(4, groups[1].num_cpus);
  EXPECT_EQ(1512000, groups[1].max_khz);
}

TEST(CPUFrequencyGroupsTest, ReadsOnlyOnlineCPUs) {
  struct CommaThousandsSeparator : std::numpunct<char> {
    char do_thousands_sep() const override { return ','; }
    std::string do_grouping() const override { return "\3"; }
  };
  std::istringstream online("0-1,4,6-7\n");
  online.imbue(
      std::locale(std::locale::classic(), new CommaThousandsSeparator));
  std::vector<int> queried;
  const auto groups = GetCPUFrequencyGroups(online, 5, [&](int cpu) {
    queried.push_back(cpu);
    return cpu < 6 ? 1512000 : 2016000;
  });
  EXPECT_EQ((std::vector<int>{0, 1, 4, 6, 7}), queried);
  ASSERT_EQ(2u, groups.size());
  EXPECT_EQ(2, groups[0].num_cpus);
  EXPECT_EQ(3, groups[1].num_cpus);
}

TEST(CPUFrequencyGroupsTest, IncompleteFrequencyData) {
  std::istringstream online("0-2");
  const auto groups = GetCPUFrequencyGroups(
      online, 3, [](int cpu) { return cpu == 2 ? 0 : 1000000 + cpu; });
  EXPECT_TRUE(groups.empty());
}

TEST(CPUFrequencyGroupsTest, InvalidOrMismatchedOnlineCPUs) {
  for (const char* cpus : {"0-1", "0-3", "0-2,", "0-1,1", "0-2x"}) {
    SCOPED_TRACE(cpus);
    std::istringstream online(cpus);
    const auto groups =
        GetCPUFrequencyGroups(online, 3, [](int cpu) { return 1000000 + cpu; });
    EXPECT_TRUE(groups.empty());
  }
}

TEST(CPUFrequencyGroupsTest, Homogeneous) {
  std::istringstream online("0-5\n");
  const auto groups =
      GetCPUFrequencyGroups(online, 6, [](int) { return 1000000; });
  ASSERT_EQ(1u, groups.size());
  EXPECT_EQ(6, groups.front().num_cpus);
  EXPECT_EQ(1000000, groups.front().max_khz);
}

}  // namespace

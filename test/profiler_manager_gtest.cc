#include <memory>
#include <vector>

#include "benchmark/benchmark_api.h"
#include "benchmark/managers.h"
#include "benchmark/registration.h"
#include "benchmark/reporter.h"
#include "benchmark/state.h"
#include "benchmark/utils.h"
#include "gtest/gtest.h"

namespace {

class TestProfilerManager : public benchmark::ProfilerManager {
 public:
  void AfterSetupStart() override { ++start_called; }
  void BeforeTeardownStop() override { ++stop_called; }

  int start_called = 0;
  int stop_called = 0;
};

class NullReporter : public benchmark::BenchmarkReporter {
 public:
  bool ReportContext(const Context& /*context*/) override { return true; }
  void ReportRuns(const std::vector<Run>& /*report*/) override {}
};

void BM_empty(benchmark::State& state) {
  for (auto _ : state) {
    auto iterations = state.iterations();
    benchmark::DoNotOptimize(iterations);
  }
}
BENCHMARK(BM_empty);

int skip_before_loop_runs = 0;

void BM_skip_before_loop(benchmark::State& state) {
  ++skip_before_loop_runs;
  state.SkipWithError("skip before loop");
  for (auto _ : state) {
  }
}
BENCHMARK(BM_skip_before_loop)->Iterations(1);

TEST(ProfilerManager, ReregisterManager) {
#if GTEST_HAS_DEATH_TEST
  // Tests only runnable in debug mode (when BM_CHECK is enabled).
#ifndef NDEBUG
#ifndef TEST_BENCHMARK_LIBRARY_HAS_NO_ASSERTIONS
  ASSERT_DEATH_IF_SUPPORTED(
      {
        std::unique_ptr<TestProfilerManager> pm(new TestProfilerManager());
        benchmark::RegisterProfilerManager(pm.get());
        benchmark::RegisterProfilerManager(pm.get());
      },
      "RegisterProfilerManager");
#endif
#endif
#endif
}

TEST(ProfilerManager, SkippedBeforeLoopDoesNotRunProfilerManager) {
  skip_before_loop_runs = 0;
  TestProfilerManager pm;
  benchmark::RegisterProfilerManager(&pm);
  NullReporter reporter;
  const size_t ran =
      benchmark::RunSpecifiedBenchmarks(&reporter, "^BM_skip_before_loop/");
  benchmark::RegisterProfilerManager(nullptr);

  EXPECT_EQ(ran, 1u);
  EXPECT_EQ(skip_before_loop_runs, 1);
  EXPECT_EQ(pm.start_called, 0);
  EXPECT_EQ(pm.stop_called, 0);
}

class StateTrackingProfilerManager : public benchmark::ProfilerManager {
 public:
  void AfterSetupStartWithState(const benchmark::State& state) override {
    start_threads.push_back(state.threads());
  }
  void BeforeTeardownStopWithState(const benchmark::State& state) override {
    stop_threads.push_back(state.threads());
  }

  std::vector<int> start_threads;
  std::vector<int> stop_threads;
};

TEST(ProfilerManager, MultithreadedPassReportsSingleThread) {
  std::vector<int> setup_threads;
  std::vector<int> teardown_threads;
  std::vector<int> run_threads;

  benchmark::RegisterBenchmark(
      "BM_ProfilerThreads",
      [&](benchmark::State& state) {
        if (state.thread_index() == 0) {
          run_threads.push_back(state.threads());
        }
        for (auto _ : state) {
        }
      })
      ->Iterations(1)
      ->Threads(4)
      ->Setup([&](const benchmark::State& state) {
        setup_threads.push_back(state.threads());
      })
      ->Teardown([&](const benchmark::State& state) {
        teardown_threads.push_back(state.threads());
      });

  StateTrackingProfilerManager pm;
  NullReporter reporter;
  benchmark::RegisterProfilerManager(&pm);
  const size_t ran =
      benchmark::RunSpecifiedBenchmarks(&reporter, "^BM_ProfilerThreads/");
  benchmark::RegisterProfilerManager(nullptr);

  EXPECT_EQ(ran, 1u);
  EXPECT_EQ(pm.start_threads, (std::vector<int>{1}));
  EXPECT_EQ(pm.stop_threads, (std::vector<int>{1}));
  EXPECT_EQ(run_threads, (std::vector<int>{4, 1}));
  EXPECT_EQ(setup_threads, (std::vector<int>{4, 1}));
  EXPECT_EQ(teardown_threads, (std::vector<int>{4, 1}));
}

}  // namespace

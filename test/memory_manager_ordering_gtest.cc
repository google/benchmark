// Setup()/Teardown() must run outside the MemoryManager Start()/Stop()
// window, as they already do outside the timed region. See #2149.

#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <mutex>
#include <vector>

#include "benchmark/benchmark_api.h"
#include "benchmark/managers.h"
#include "benchmark/reporter.h"
#include "benchmark/registration.h"
#include "benchmark/state.h"
#include "gtest/gtest.h"

namespace benchmark {
namespace {

class OrderingMemoryManager : public MemoryManager {
 public:
  void Start() override {
    in_measurement_window = true;
    ran = true;
  }

  void Stop(Result& result) override {
    EXPECT_TRUE(in_measurement_window);
    in_measurement_window = false;
    result.num_allocs = 0;
    result.max_bytes_used = 0;
  }

  bool in_measurement_window = false;
  bool ran = false;
};

// Records reported runs without printing.
class RecordingReporter : public BenchmarkReporter {
 public:
  bool ReportContext(const Context&) override { return true; }
  void ReportRuns(const std::vector<Run>& runs) override {
    recorded.insert(recorded.end(), runs.begin(), runs.end());
  }
  std::vector<Run> recorded;
};

class MemoryManagerOrdering : public testing::Test {
 protected:
  void TearDown() override {
    RegisterMemoryManager(nullptr);
    ClearRegisteredBenchmarks();
  }
};

}  // namespace

TEST_F(MemoryManagerOrdering, SetupTeardownRunOutsideMeasurementWindow) {
  OrderingMemoryManager mm;
  bool setup_ran = false;
  bool teardown_ran = false;

  RegisterBenchmark("BM_ordering",
                    [](State& state) {
                      for (auto _ : state) {
                      }
                    })
      ->Iterations(1)
      ->Setup([&](const State&) {
        EXPECT_FALSE(mm.in_measurement_window)
            << "Setup ran inside the MemoryManager Start/Stop window";
        setup_ran = true;
      })
      ->Teardown([&](const State&) {
        EXPECT_FALSE(mm.in_measurement_window)
            << "Teardown ran inside the MemoryManager Start/Stop window";
        teardown_ran = true;
      });

  RegisterMemoryManager(&mm);
  RecordingReporter reporter;
  const size_t ran = RunSpecifiedBenchmarks(&reporter);

  EXPECT_EQ(ran, 1u);
  EXPECT_TRUE(mm.ran) << "MemoryManager measurement pass never ran";
  EXPECT_TRUE(setup_ran) << "Setup callback never ran";
  EXPECT_TRUE(teardown_ran) << "Teardown callback never ran";
  EXPECT_FALSE(mm.in_measurement_window);
}

TEST_F(MemoryManagerOrdering, SkippedBeforeLoopDoesNotStartMemoryManager) {
  OrderingMemoryManager mm;

  RegisterBenchmark("BM_skip_before_loop", [](State& state) {
    state.SkipWithError("skip before loop");
    for (auto _ : state) {
    }
  })->Iterations(1);

  RegisterMemoryManager(&mm);
  RecordingReporter reporter;
  const size_t ran = RunSpecifiedBenchmarks(&reporter);

  EXPECT_EQ(ran, 1u);
  EXPECT_FALSE(mm.ran);
  ASSERT_EQ(reporter.recorded.size(), 1u);
  EXPECT_EQ(reporter.recorded[0].memory_result.memory_iterations, 0);
}

TEST_F(MemoryManagerOrdering, MultithreadedPassReportsSingleThread) {
  OrderingMemoryManager mm;
  std::vector<int> setup_threads;
  std::vector<int> teardown_threads;
  bool memory_pass_threads_is_one = false;
  bool benchmark_pass_threads_is_four = false;

  class SyncFixture : public Fixture {
   public:
    SyncFixture(const OrderingMemoryManager& mm_ref, bool& mm_one,
                bool& bm_four)
        : mm_(mm_ref), mm_one_(mm_one), bm_four_(bm_four) {
      SetName("MultithreadedSync");
    }

    void SetUp(const State& state) override { Sync(state.threads()); }

    void TearDown(const State& state) override { Sync(state.threads()); }

    void BenchmarkCase(State& state) override {
      if (mm_.in_measurement_window) {
        if (state.threads() == 1) {
          mm_one_ = true;
        }
      } else {
        if (state.threads() == 4) {
          bm_four_ = true;
        }
      }
      for (auto _ : state) {
      }
    }

   private:
    void Sync(int thread_count) {
      std::unique_lock<std::mutex> lock(mutex_);
      int gen = generation_;
      if (++arrived_ == thread_count) {
        arrived_ = 0;
        ++generation_;
        cv_.notify_all();
      } else {
        ASSERT_TRUE(cv_.wait_for(lock, std::chrono::seconds(5), [&] {
          return generation_ != gen;
        })) << "Timed out waiting for all threads; state.threads() was wrong";
      }
    }

    const OrderingMemoryManager& mm_;
    bool& mm_one_;
    bool& bm_four_;
    std::mutex mutex_;
    std::condition_variable cv_;
    int arrived_ = 0;
    int generation_ = 0;
  };

  internal::RegisterBenchmarkInternal(
      internal::make_unique<SyncFixture>(mm, memory_pass_threads_is_one,
                                         benchmark_pass_threads_is_four))
      ->Iterations(1)
      ->Threads(4)
      ->Setup([&](const State& state) {
        setup_threads.push_back(state.threads());
      })
      ->Teardown([&](const State& state) {
        teardown_threads.push_back(state.threads());
      });

  RegisterMemoryManager(&mm);
  RecordingReporter reporter;
  const size_t ran = RunSpecifiedBenchmarks(&reporter);

  EXPECT_EQ(ran, 1u);
  EXPECT_TRUE(mm.ran);
  EXPECT_TRUE(memory_pass_threads_is_one);
  EXPECT_TRUE(benchmark_pass_threads_is_four);
  EXPECT_EQ(setup_threads, (std::vector<int>{4, 1}));
  EXPECT_EQ(teardown_threads, (std::vector<int>{4, 1}));
}

}  // namespace benchmark

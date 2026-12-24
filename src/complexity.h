// Copyright 2016 Ismael Jimenez Martinez. All rights reserved.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Source project : https://github.com/ismaelJimenez/cpp.leastsq
// Adapted to be used with google benchmark

#ifndef COMPLEXITY_H_
#define COMPLEXITY_H_

#include <string>
#include <vector>

#include "benchmark/export.h"
#include "benchmark/reporter.h"
#include "benchmark/statistics.h"

namespace benchmark {

inline bool IsComplexityReport(const BenchmarkReporter::Run& run) {
  return run.report_big_o || run.report_rms ||
         (run.run_type == BenchmarkReporter::Run::RT_Aggregate &&
          run.complexity != oNone && run.iterations == 0 &&
          run.aggregate_name == "Offset");
}

// Return BigO, the optional fitted offset, and RMS for the specified reports.
// If 'reports.size() < 2' an empty vector is returned.
BENCHMARK_EXPORT
std::vector<BenchmarkReporter::Run> ComputeBigO(
    const std::vector<BenchmarkReporter::Run>& reports,
    internal::ComplexityOffsetMode offset_mode);

// This data structure holds a complexity fit result:
//   - coef        : Estimated coefficient for the high-order term as
//                   interpolated from data.
//   - offset      : Fitted constant term, in seconds per iteration.
//   - rms         : Normalized Root Mean Squared Error.
//   - complexity  : Scalability form (e.g. oN, oNLogN). When a specific form
//                   is requested, this returns that form. When BigO::oAuto is
//                   selected, this returns the best fitting curve detected.

struct LeastSq {
  LeastSq() : coef(0.0), offset(0.0), rms(0.0), complexity(oNone) {}

  double coef;
  double offset;
  double rms;
  BigO complexity;
};

// Function to return an string for the calculated complexity
std::string GetBigOString(BigO complexity);

}  // end namespace benchmark

#endif  // COMPLEXITY_H_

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

#include "complexity.h"

#include <cmath>

#include "benchmark/reporter.h"
#include "benchmark/statistics.h"
#include "benchmark/types.h"
#include "check.h"

namespace benchmark {

namespace {

// Internal function to calculate the different scalability forms
BigOFunc* FittingCurve(BigO complexity) {
  switch (complexity) {
    case oN:
      return [](ComplexityN n) -> double { return static_cast<double>(n); };
    case oNSquared:
      return [](ComplexityN n) -> double { return std::pow(n, 2); };
    case oNCubed:
      return [](ComplexityN n) -> double { return std::pow(n, 3); };
    case oLogN:
      return [](ComplexityN n) -> double {
        if (n <= 1) return 0.0;
        return std::log2(static_cast<double>(n));
      };
    case oNLogN:
      return [](ComplexityN n) -> double {
        if (n <= 1) return 0.0;
        return static_cast<double>(n) * std::log2(static_cast<double>(n));
      };
    case o1:
    default:
      return [](ComplexityN) { return 1.0; };
  }
}

}  // end namespace

// Function to return an string for the calculated complexity
std::string GetBigOString(BigO complexity) {
  switch (complexity) {
    case oN:
      return "N";
    case oNSquared:
      return "N^2";
    case oNCubed:
      return "N^3";
    case oLogN:
      return "lgN";
    case oNLogN:
      return "NlgN";
    case o1:
      return "(1)";
    default:
      return "f(N)";
  }
}

namespace {

double FitSlope(const std::vector<double>& x, const std::vector<double>& y) {
  double sum_xx = 0.0;
  double sum_xy = 0.0;
  for (size_t i = 0; i < x.size(); ++i) {
    sum_xx += x[i] * x[i];
    sum_xy += x[i] * y[i];
  }
  return std::fpclassify(sum_xx) == FP_ZERO ? 0.0 : sum_xy / sum_xx;
}

// Fit time = coef * curve(N) + offset.
// In kFitNonNegative mode, first fit centered around the sample mean (shifted
// by the first observation so large, closely spaced curve values stay
// accurate). When the unconstrained intercept is nonpositive—or in kFixedZero
// mode—use the same slope and RMS formulas in uncentered coordinates with
// offset = 0.0.
//
// For background on linear least squares, see:
// https://en.wikipedia.org/wiki/Least_squares#Least_squares,_regression_analysis_and_statistics
class ComplexityFitter {
 public:
  explicit ComplexityFitter(internal::ComplexityOffsetMode offset_mode)
      : offset_mode_(offset_mode) {}

  LeastSq Fit(const std::vector<ComplexityN>& n,
              const std::vector<double>& time, BigOFunc* fitting_curve) const {
    const double count = static_cast<double>(n.size());
    std::vector<double> curve_values(n.size());
    double sum_time = 0.0;
    for (size_t i = 0; i < n.size(); ++i) {
      curve_values[i] = fitting_curve(n[i]);
      sum_time += time[i];
    }

    LeastSq result;
    result.complexity = oLambda;
    const std::vector<double>* fit_x = &curve_values;
    const std::vector<double>* fit_y = &time;
    std::vector<double> centered_x;
    std::vector<double> centered_y;
    double mean_time = sum_time / count;

    if (offset_mode_ == internal::ComplexityOffsetMode::kFitNonNegative) {
      const double first_x = curve_values.front();
      const double first_y = time.front();
      centered_x.resize(n.size());
      centered_y.resize(n.size());
      double mean_dx = 0.0;
      double mean_dy = 0.0;
      for (size_t i = 1; i < n.size(); ++i) {
        centered_x[i] = curve_values[i] - first_x;
        centered_y[i] = time[i] - first_y;
        mean_dx += centered_x[i];
        mean_dy += centered_y[i];
      }
      mean_dx /= count;
      mean_dy /= count;
      for (size_t i = 0; i < n.size(); ++i) {
        centered_x[i] -= mean_dx;
        centered_y[i] -= mean_dy;
      }

      const double coef = FitSlope(centered_x, centered_y);
      const double offset =
          std::fma(-coef, first_x, first_y) + std::fma(-coef, mean_dx, mean_dy);
      if (offset > 0.0) {
        result.coef = coef;
        result.offset = offset;
        fit_x = &centered_x;
        fit_y = &centered_y;
        mean_time = first_y + mean_dy;
      }
    }

    if (fit_x == &curve_values) {
      result.coef = FitSlope(*fit_x, *fit_y);
      result.offset = 0.0;
    }

    double sum_sq_err = 0.0;
    for (size_t i = 0; i < n.size(); ++i) {
      const double residual = (*fit_y)[i] - result.coef * (*fit_x)[i];
      sum_sq_err += residual * residual;
    }
    result.rms = std::fpclassify(mean_time) == FP_ZERO
                     ? 0.0
                     : std::sqrt(sum_sq_err / count) / mean_time;
    return result;
  }

  LeastSq Fit(const std::vector<ComplexityN>& n,
              const std::vector<double>& time, const BigO complexity) const {
    BM_CHECK_EQ(n.size(), time.size());
    BM_CHECK_GE(n.size(), 2);  // Do not compute fitting curve if less than two
                               // benchmark runs are given
    BM_CHECK_NE(complexity, oNone);

    LeastSq best_fit;

    if (complexity == oAuto) {
      std::vector<BigO> fit_curves = {oLogN, oN, oNLogN, oNSquared, oNCubed};

      // Take o1 as default best fitting curve
      best_fit = Fit(n, time, FittingCurve(o1));
      best_fit.complexity = o1;

      // Compute all possible fitting curves and stick to the best one
      for (const auto& fit : fit_curves) {
        LeastSq current_fit = Fit(n, time, FittingCurve(fit));
        if (current_fit.rms < best_fit.rms) {
          best_fit = current_fit;
          best_fit.complexity = fit;
        }
      }
    } else {
      best_fit = Fit(n, time, FittingCurve(complexity));
      best_fit.complexity = complexity;
    }

    return best_fit;
  }

 private:
  internal::ComplexityOffsetMode offset_mode_;
};

}  // end namespace

std::vector<BenchmarkReporter::Run> ComputeBigO(
    const std::vector<BenchmarkReporter::Run>& reports,
    internal::ComplexityOffsetMode offset_mode) {
  typedef BenchmarkReporter::Run Run;
  std::vector<Run> results;

  if (reports.size() < 2) {
    return results;
  }

  // Accumulators.
  std::vector<ComplexityN> n;
  std::vector<double> real_time;
  std::vector<double> cpu_time;

  // Populate the accumulators.
  for (const Run& run : reports) {
    n.push_back(run.complexity_n.value());
    real_time.push_back(run.real_accumulated_time /
                        static_cast<double>(run.iterations));
    cpu_time.push_back(run.cpu_accumulated_time /
                       static_cast<double>(run.iterations));
  }

  LeastSq result_cpu;
  LeastSq result_real;
  const ComplexityFitter fitter(offset_mode);

  if (reports[0].complexity == oLambda) {
    result_cpu = fitter.Fit(n, cpu_time, reports[0].complexity_lambda);
    result_real = fitter.Fit(n, real_time, reports[0].complexity_lambda);
  } else {
    const BigO* InitialBigO = &reports[0].complexity;
    const bool use_real_time_for_initial_big_o =
        reports[0].use_real_time_for_initial_big_o;
    if (use_real_time_for_initial_big_o) {
      result_real = fitter.Fit(n, real_time, *InitialBigO);
      InitialBigO = &result_real.complexity;
      // The Big-O complexity for CPU time must have the same Big-O function!
    }
    result_cpu = fitter.Fit(n, cpu_time, *InitialBigO);
    InitialBigO = &result_cpu.complexity;
    if (!use_real_time_for_initial_big_o) {
      result_real = fitter.Fit(n, real_time, *InitialBigO);
    }
  }

  // Drop the 'args' when reporting complexity.
  auto run_name = reports[0].run_name;
  run_name.args.clear();

  // Get the data from the accumulator to BenchmarkReporter::Run's.
  Run big_o;
  big_o.run_name = run_name;
  big_o.family_index = reports[0].family_index;
  big_o.per_family_instance_index = reports[0].per_family_instance_index;
  big_o.run_type = BenchmarkReporter::Run::RT_Aggregate;
  big_o.repetitions = reports[0].repetitions;
  big_o.repetition_index = Run::no_repetition_index;
  big_o.threads = reports[0].threads;
  big_o.aggregate_name = "BigO";
  big_o.aggregate_unit = StatisticUnit::kTime;
  big_o.report_label = reports[0].report_label;
  big_o.iterations = 0;
  big_o.real_accumulated_time = result_real.coef;
  big_o.cpu_accumulated_time = result_cpu.coef;
  big_o.report_big_o = true;
  big_o.complexity = result_cpu.complexity;
  big_o.time_unit = reports[0].time_unit;

  // All the time results are reported after being multiplied by the
  // time unit multiplier. But since RMS is a relative quantity it
  // should not be multiplied at all. So, here, we _divide_ it by the
  // multiplier so that when it is multiplied later the result is the
  // correct one.
  double multiplier = GetTimeUnitMultiplier(reports[0].time_unit);

  // Only add label to mean/stddev if it is same for all runs
  Run rms;
  rms.run_name = run_name;
  rms.family_index = reports[0].family_index;
  rms.per_family_instance_index = reports[0].per_family_instance_index;
  rms.run_type = BenchmarkReporter::Run::RT_Aggregate;
  rms.aggregate_name = "RMS";
  rms.aggregate_unit = StatisticUnit::kPercentage;
  rms.report_label = big_o.report_label;
  rms.iterations = 0;
  rms.repetition_index = Run::no_repetition_index;
  rms.repetitions = reports[0].repetitions;
  rms.threads = reports[0].threads;
  rms.real_accumulated_time = result_real.rms / multiplier;
  rms.cpu_accumulated_time = result_cpu.rms / multiplier;
  rms.report_rms = true;
  rms.complexity = result_cpu.complexity;
  // don't forget to keep the time unit, or we won't be able to
  // recover the correct value.
  rms.time_unit = reports[0].time_unit;

  results.push_back(big_o);
  if (offset_mode == internal::ComplexityOffsetMode::kFitNonNegative) {
    Run offset = big_o;
    offset.aggregate_name = "Offset";
    offset.report_big_o = false;
    offset.real_accumulated_time = result_real.offset;
    offset.cpu_accumulated_time = result_cpu.offset;
    results.push_back(offset);
  }
  results.push_back(rms);
  return results;
}

}  // end namespace benchmark

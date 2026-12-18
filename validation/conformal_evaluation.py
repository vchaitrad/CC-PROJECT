"""Evaluate split-conformal runtime bounds on held-out Alibaba residuals.

Calibration and evaluation jobs are separated by job_name with the same
GroupShuffleSplit(random_state=73) used by models/runtime_cdf.py.  Coverage
is measured on jobs that were NOT used for calibration.  These results
describe trace data only; the predictor does not transfer to local jobs.
"""

import csv
import sys
from pathlib import Path

import numpy as np
from sklearn.model_selection import GroupShuffleSplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from models.runtime_cdf import RuntimeResidualCDF

SOURCE = Path("validation/alibaba_holdout_predictions.csv")
OUTPUT = Path("results/conformal_calibration.csv")


def load_split():
    residuals, groups = [], []
    with SOURCE.open(newline="") as handle:
        for row in csv.DictReader(handle):
            actual = float(row["actual_seconds"])
            p50 = float(row["p50_seconds"])
            if actual <= 0 or p50 <= 0:
                continue
            residuals.append(np.log(actual / p50))
            groups.append(row["job_name"])

    residuals = np.asarray(residuals)
    groups = np.asarray(groups)
    splitter = GroupShuffleSplit(
        n_splits=1, test_size=0.5, random_state=73
    )
    cal_idx, eval_idx = next(
        splitter.split(np.arange(len(residuals)), groups=groups)
    )
    return residuals[cal_idx], residuals[eval_idx], len(set(groups[cal_idx])), len(set(groups[eval_idx]))


def main():
    cdf = RuntimeResidualCDF(SOURCE)
    calibration, evaluation, cal_jobs, eval_jobs = load_split()

    rows = []
    for tau in (0.50, 0.80, 0.90):
        level = cdf.conformal_level(tau, len(calibration))
        conformal_residual = float(
            np.quantile(calibration, level, method="higher")
        )
        empirical_residual = float(np.quantile(calibration, tau))
        conformal_coverage = float(np.mean(evaluation <= conformal_residual))
        empirical_coverage = float(np.mean(evaluation <= empirical_residual))

        rows.append({
            "target_coverage": tau,
            "calibration_jobs": cal_jobs,
            "calibration_rows": len(calibration),
            "evaluation_jobs": eval_jobs,
            "evaluation_rows": len(evaluation),
            "finite_sample_level": level,
            "conformal_upper_over_p50": float(np.exp(conformal_residual)),
            "conformal_eval_coverage": conformal_coverage,
            "empirical_eval_coverage": empirical_coverage,
            "random_seed": 73,
        })

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    for row in rows:
        print(
            f'target={row["target_coverage"]:.2f} '
            f'level={row["finite_sample_level"]:.5f} '
            f'conformal coverage={row["conformal_eval_coverage"]:.4f} '
            f'empirical coverage={row["empirical_eval_coverage"]:.4f} '
            f'upper/p50={row["conformal_upper_over_p50"]:.3f}'
        )
    print(f"Saved: {OUTPUT}")


if __name__ == "__main__":
    main()

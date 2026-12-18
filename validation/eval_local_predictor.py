"""Task 6 — Local runtime predictor evaluation (read-only, no retraining).

Evaluates the existing AlibabaQuantilePredictor against the 102 genuine
Kubernetes measurements in validation/kubernetes_cpu_extended.csv.

The predictor is NOT retrained or modified. It was trained on Alibaba
batch-trace data; the local measurements are a completely separate holdout
set, so there is no data leakage.

Outputs:
  results/local_predictor_eval.csv  — per-quantile metrics
  results/local_predictor_eval_detail.csv  — per-job predictions vs actuals
"""

import csv
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sklearn.metrics import mean_absolute_error, mean_pinball_loss

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from models.alibaba_quantile_predictor import AlibabaQuantilePredictor

SOURCE = Path("validation/kubernetes_cpu_extended.csv")
OUTPUT = Path("results/local_predictor_eval.csv")
DETAIL = Path("results/local_predictor_eval_detail.csv")
QUANTILES = (0.50, 0.80, 0.90)


def load_measurements(path):
    """Load local Kubernetes measurements.  Exclude rows with invalid
    (non-finite or negative) container_seconds."""
    rows = []
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            try:
                actual = float(r["container_seconds"])
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(actual) or actual <= 0:
                continue  # skip invalid (e.g. -2.0 outlier)
            try:
                cpu_m = float(r["cpu_millicores"])
                mem_mib = float(r["memory_mib"])
            except (KeyError, TypeError, ValueError):
                continue
            rows.append({
                "job": r["job"],
                "work_units": int(r["work_units"]),
                "repeat": int(r["repeat"]),
                "cpu_millicores": cpu_m,
                "memory_mib": mem_mib,
                "container_seconds": actual,
                "node": r.get("node", ""),
            })
    return rows


def pinball_loss(actual, predicted, alpha):
    """Quantile pinball loss.  Accepts array-like inputs."""
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    diff = actual - predicted
    return float(np.mean(np.where(diff >= 0, alpha * diff, (alpha - 1) * diff)))


def main():
    predictor = AlibabaQuantilePredictor()
    rows = load_measurements(SOURCE)

    print("Local predictor evaluation")
    print("Source: {}".format(SOURCE))
    print("Valid measurements: {}".format(len(rows)))

    # Count excluded invalid rows for reporting
    total_raw = 0
    with open(SOURCE, newline="") as f:
        for _ in csv.DictReader(f):
            total_raw += 1
    print("Excluded invalid rows: {}".format(total_raw - len(rows)))
    print()

    # Per-job predictions
    detail_rows = []
    for r in rows:
        plan_cpu = r["cpu_millicores"]  # already in millicores
        plan_mem = r["memory_mib"] / 1024.0  # MiB -> GiB
        pred = predictor.predict(1, 1, plan_cpu, plan_mem)
        detail_rows.append({
            "job": r["job"],
            "work_units": r["work_units"],
            "repeat": r["repeat"],
            "cpu_millicores": r["cpu_millicores"],
            "memory_mib": r["memory_mib"],
            "plan_cpu": plan_cpu,
            "plan_mem": plan_mem,
            "actual_seconds": r["container_seconds"],
            "p50_seconds": pred["p50"],
            "p80_seconds": pred["p80"],
            "p90_seconds": pred["p90"],
            "node": r["node"],
        })

    # Aggregate metrics per quantile
    summary_rows = []
    for q in QUANTILES:
        q_str = "P{}".format(int(q * 100))
        pred_col = "{}_seconds".format(q_str.lower())
        actuals = [r["actual_seconds"] for r in detail_rows]
        preds = [r[pred_col] for r in detail_rows]

        coverage = float(np.mean(np.array(actuals) <= np.array(preds)))
        mae = mean_absolute_error(actuals, preds)
        pinball = pinball_loss(np.array(actuals), np.array(preds), q)
        abs_errors = np.abs(np.array(actuals) - np.array(preds))
        median_ae = float(np.median(abs_errors))
        max_ae = float(np.max(abs_errors))

        summary_rows.append({
            "quantile": q_str,
            "target_coverage": q,
            "observed_coverage": round(coverage, 6),
            "mae_seconds": round(mae, 6),
            "pinball_loss": round(pinball, 6),
            "median_ae_seconds": round(median_ae, 6),
            "max_ae_seconds": round(max_ae, 6),
            "n_measurements": len(detail_rows),
            "evaluation_type": "local_k8s_holdout",
            "note": "Predictor trained on Alibaba trace; NOT retrained on local data.",
        })

    # Write outputs
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    sfields = sorted(summary_rows[0].keys())
    with OUTPUT.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=sfields)
        w.writeheader()
        w.writerows(summary_rows)

    dfields = sorted(detail_rows[0].keys())
    with DETAIL.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=dfields)
        w.writeheader()
        w.writerows(detail_rows)

    # Print summary
    print("{:<10} {:>12} {:>10} {:>12} {:>12} {:>14} {:>14}".format(
        "Quantile", "Coverage", "Target", "MAE (s)", "Pinball", "Median AE (s)", "Max AE (s)"))
    for r in summary_rows:
        print("{:<10} {:>12.4f} {:>10.2f} {:>12.4f} {:>12.4f} {:>14.4f} {:>14.4f}".format(
            r["quantile"], r["observed_coverage"], r["target_coverage"],
            r["mae_seconds"], r["pinball_loss"], r["median_ae_seconds"],
            r["max_ae_seconds"]))
    print()
    print("Saved: {}".format(OUTPUT))
    print("Saved: {}".format(DETAIL))

    # Per-CPU breakdown
    print("Per-CPU prediction summary (P90):")
    for cpu in sorted(set(r["cpu_millicores"] for r in detail_rows)):
        subset = [r for r in detail_rows if r["cpu_millicores"] == cpu]
        actuals = [r["actual_seconds"] for r in subset]
        p90s = [r["p90_seconds"] for r in subset]
        cov = float(np.mean(np.array(actuals) <= np.array(p90s)))
        mae = mean_absolute_error(actuals, p90s)
        print("  CPU={}m: n={}, P90 coverage={:.3f}, MAE={:.2f}s".format(
            cpu, len(subset), cov, mae))


if __name__ == "__main__":
    main()

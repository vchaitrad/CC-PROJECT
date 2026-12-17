import csv
from pathlib import Path

import numpy as np
from sklearn.model_selection import GroupShuffleSplit


class RuntimeResidualCDF:
    """
    Empirical runtime CDF calibrated from held-out Alibaba predictions.

    Uses log(actual_runtime / predicted_P50) residuals.
    Calibration and evaluation records are separated by job_name.
    """

    def __init__(self, prediction_file, min_task_samples=500):
        self.prediction_file = Path(prediction_file)
        self.min_task_samples = int(min_task_samples)

        rows = []
        with self.prediction_file.open(newline="") as f:
            for row in csv.DictReader(f):
                actual = float(row["actual_seconds"])
                p50 = float(row["p50_seconds"])

                if actual <= 0 or p50 <= 0:
                    continue

                rows.append({
                    "job_name": row["job_name"],
                    "task_type": str(row["task_type"]),
                    "residual": float(np.log(actual / p50)),
                })

        if len(rows) < 100:
            raise ValueError(
                "Insufficient holdout records to calibrate runtime CDF."
            )

        groups = np.asarray([r["job_name"] for r in rows])
        indices = np.arange(len(rows))

        splitter = GroupShuffleSplit(
            n_splits=1, test_size=0.5, random_state=73
        )
        calibration_idx, evaluation_idx = next(
            splitter.split(indices, groups=groups)
        )

        calibration = [rows[i] for i in calibration_idx]

        self.pooled = np.sort(
            np.asarray([r["residual"] for r in calibration])
        )

        self.by_task = {}
        for task in set(r["task_type"] for r in calibration):
            values = [
                r["residual"] for r in calibration
                if r["task_type"] == task
            ]
            if len(values) >= self.min_task_samples:
                self.by_task[task] = np.sort(np.asarray(values))

        self.calibration_rows = len(calibration_idx)
        self.evaluation_rows = len(evaluation_idx)
        self.calibration_jobs = len(set(groups[calibration_idx]))
        self.evaluation_jobs = len(set(groups[evaluation_idx]))

    def _distribution(self, task_type=None):
        if task_type is not None:
            values = self.by_task.get(str(task_type))
            if values is not None:
                return values
        return self.pooled

    def cdf(self, runtime_limit, p50, task_type=None):
        """Estimate P(runtime <= runtime_limit | job features)."""
        runtime_limit = float(runtime_limit)
        p50 = float(p50)

        if runtime_limit <= 0:
            return 0.0
        if p50 <= 0:
            raise ValueError("P50 prediction must be positive.")

        residual_limit = np.log(runtime_limit / p50)
        values = self._distribution(task_type)

        return float(
            np.searchsorted(values, residual_limit, side="right")
            / len(values)
        )

    def quantile(self, tau, p50, task_type=None):
        """Estimate a runtime quantile using calibrated residuals."""
        tau = float(tau)
        p50 = float(p50)

        if not 0 < tau < 1:
            raise ValueError("tau must be between 0 and 1.")
        if p50 <= 0:
            raise ValueError("P50 prediction must be positive.")

        values = self._distribution(task_type)
        residual = float(np.quantile(values, tau))
        return float(p50 * np.exp(residual))

    def node_metrics(
        self, deadline, now, p50, task_type,
        feasible_nodes, tau=0.90
    ):
        """
        Eq. (3): rho_i = min_n [1 - F_i(d_i - now - start_delay_n)]
        Eq. (4): sigma_i(n) = d_i - now - start_delay_n - q_tau
        """
        if not feasible_nodes:
            raise ValueError(
                "Equation 3 requires at least one feasible node "
                "with an explicit start_delay."
            )

        q_tau = self.quantile(tau, p50, task_type)
        results = []

        for node in feasible_nodes:
            if "start_delay" not in node:
                raise ValueError(
                    "Each feasible node must provide start_delay."
                )

            delay = float(node["start_delay"])
            available_runtime = (
                float(deadline) - float(now) - delay
            )

            probability = 1.0 - self.cdf(
                available_runtime, p50, task_type
            )
            sigma = available_runtime - q_tau

            results.append({
                "node": str(node.get("node", "unknown")),
                "start_delay": delay,
                "risk": min(1.0, max(0.0, probability)),
                "slack": sigma,
                "available_runtime": available_runtime,
            })

        best_risk_node = min(results, key=lambda x: x["risk"])
        best_slack_node = max(results, key=lambda x: x["slack"])

        return {
            "risk": best_risk_node["risk"],
            "risk_node": best_risk_node["node"],
            "slack": best_slack_node["slack"],
            "slack_node": best_slack_node["node"],
            "quantile_runtime": q_tau,
            "node_results": results,
        }

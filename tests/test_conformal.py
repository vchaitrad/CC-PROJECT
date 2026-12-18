"""Mathematical and integration tests for conformal runtime calibration."""

import unittest

import numpy as np

from models.runtime_cdf import RuntimeResidualCDF
from rfds_integrated import RFDSScheduler
from admission import AdmissionController


class FakePredictor:
    def predict(self, task_type, instance_num, plan_cpu, plan_mem):
        return {"p50": 10.0, "p80": 15.0, "p90": 20.0}


def tiny_cdf(values):
    cdf = RuntimeResidualCDF.__new__(RuntimeResidualCDF)
    cdf.pooled = np.sort(np.asarray(values, dtype=float))
    cdf.by_task = {}
    cdf.runtime_tau = 0.9
    return cdf


def scheduler_with(cdf, conformal):
    s = RFDSScheduler.__new__(RFDSScheduler)
    s.cpu_capacity = 4000.0
    s.mem_capacity = 5.32
    s.tenant_weights = {"A": 1.0}
    s.lambda_fairness = 1.0
    s.tenant_usage = {"A": {"cpu": 0.0, "mem": 0.0}}
    s.active_usage = {"A": {"cpu": 0.0, "mem": 0.0}}
    s.reservations = {}
    s._active_jobs = set()
    s._lock = __import__("threading").RLock()
    s.dominant_share_seconds = {"A": 0.0}
    s._last_fairness_time = 0.0
    s.runtime_cdf = cdf
    s.predictor = FakePredictor()
    s.runtime_tau = 0.9
    s.use_conformal = conformal
    s.marginal_risk_threshold = None
    s.admission = AdmissionController()
    return s


class ConformalMathTests(unittest.TestCase):
    def test_finite_sample_level(self):
        cdf = tiny_cdf(range(100))
        # n=99, tau=0.9 -> ceil(100*0.9)/99 = 90/99
        self.assertAlmostEqual(
            cdf.conformal_level(0.9, 99), 90 / 99, places=9
        )
        self.assertEqual(cdf.conformal_level(0.9, 99) <= 1.0, True)
        with self.assertRaises(ValueError):
            cdf.conformal_level(1.0, 99)

    def test_upper_bound_is_larger_than_empirical_quantile(self):
        cdf = tiny_cdf(np.linspace(-1, 1, 100))
        empirical = cdf.quantile(0.9, p50=10.0)
        conformal, level = cdf.conformal_quantile(0.9, p50=10.0)
        self.assertGreater(level, 0.9)
        self.assertGreater(conformal, empirical)

    def test_coverage_on_held_out_residuals(self):
        rng = np.random.default_rng(7)
        calibration = rng.normal(0, 0.5, 500)
        evaluation = rng.normal(0, 0.5, 500)
        cdf = tiny_cdf(calibration)
        residual, _ = cdf.conformal_quantile(0.9, p50=1.0)
        residual = np.log(residual)
        coverage = float(np.mean(evaluation <= residual))
        self.assertGreaterEqual(coverage, 0.85)
        self.assertLessEqual(coverage, 0.97)


class ConformalIntegrationTests(unittest.TestCase):
    def test_scheduler_uses_conformal_q4_when_enabled(self):
        base = tiny_cdf(np.linspace(-1, 1, 100))
        conventional = scheduler_with(base, False)
        conformal = scheduler_with(base, True)

        job = {
            "job_id": "c1", "tenant": "A", "task_type": 1,
            "instance_num": 1, "plan_cpu": 10, "plan_mem": 0.1,
            "deadline": 100,
            "feasible_nodes": [{"node": "n1", "start_delay": 0.0}],
        }
        _, plain = conventional.schedule([job])
        _, adjusted = conformal.schedule([job])

        self.assertEqual(plain[0]["eq4_quantile_source"], "empirical")
        self.assertEqual(adjusted[0]["eq4_quantile_source"], "conformal")
        # A conservative (larger) runtime quantile reduces Eq(4) slack.
        self.assertLess(adjusted[0]["eq4_slack"], plain[0]["eq4_slack"])
        self.assertEqual(adjusted[0]["eq34_status"], "calculated")


if __name__ == "__main__":
    unittest.main()

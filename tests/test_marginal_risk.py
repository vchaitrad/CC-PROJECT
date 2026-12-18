"""Mathematical and integration tests for marginal-risk admission."""

import threading
import unittest

from admission import AdmissionController
from rfds_integrated import RFDSScheduler


class Predictor:
    def predict(self, task_type, instance_num, plan_cpu, plan_mem):
        return {"p50": 10.0, "p80": 15.0, "p90": 20.0}


class GradCDF:
    """Linear CDF F(t) = clip(t / (2*p50), 0, 1) for graded risk."""

    def cdf(self, runtime, p50, task_type=None):
        return min(1.0, max(0.0, float(runtime) / (2.0 * float(p50))))

    def quantile(self, tau, p50, task_type=None):
        return 2.0 * float(p50) * tau

    def node_metrics(self, deadline, now, p50, task_type,
                     feasible_nodes, tau=0.90, conformal=False):
        q = self.quantile(tau, p50)
        results = []
        for node in feasible_nodes:
            available = float(deadline) - float(now) - float(node["start_delay"])
            results.append({
                "node": node["node"], "start_delay": node["start_delay"],
                "risk": 1.0 - self.cdf(available, p50),
                "slack": available - q, "available_runtime": available,
            })
        return {
            "risk": min(r["risk"] for r in results),
            "risk_node": results[0]["node"],
            "slack": max(r["slack"] for r in results),
            "slack_node": results[0]["node"],
            "quantile_runtime": q, "node_results": results,
        }


def make_scheduler(threshold=None, cpu=1000.0, mem=1.0):
    s = RFDSScheduler.__new__(RFDSScheduler)
    s.cpu_capacity = cpu
    s.mem_capacity = mem
    s.tenant_weights = {"A": 1.0}
    s.lambda_fairness = 1.0
    s.tenant_usage = {"A": {"cpu": 0.0, "mem": 0.0}}
    s.active_usage = {"A": {"cpu": 0.0, "mem": 0.0}}
    s.reservations = {}
    s._active_jobs = set()
    s._lock = threading.RLock()
    s.dominant_share_seconds = {"A": 0.0}
    s._last_fairness_time = 0.0
    s.predictor = Predictor()
    s.admission = AdmissionController()
    s.runtime_cdf = GradCDF()
    s.runtime_tau = 0.9
    s.use_conformal = False
    s.marginal_risk_threshold = threshold
    return s


def candidate(job_id, cpu, mem=0.1):
    return {
        "job_id": job_id, "tenant": "A", "task_type": 1,
        "instance_num": 1, "plan_cpu": cpu, "plan_mem": mem,
        "deadline": 100,
    }


EXPOSED = [{
    "deadline": 15.0, "task_type": 1, "p50": 10.0, "start_delay": 0.0
}]


class MarginalMathTests(unittest.TestCase):
    def test_no_exposed_jobs_gives_zero(self):
        s = make_scheduler()
        item = {"job": candidate("a", 100), "pred": {50: 10.0}}
        self.assertEqual(s._marginal_risk(item, [], now=0), 0.0)

    def test_risk_grows_with_candidate_resource_share(self):
        s = make_scheduler()
        small = {"job": candidate("a", 100), "pred": {50: 10.0}}
        large = {"job": candidate("b", 1000), "pred": {50: 10.0}}
        small_risk = s._marginal_risk(small, EXPOSED, now=0)
        large_risk = s._marginal_risk(large, EXPOSED, now=0)
        self.assertGreater(large_risk, small_risk)
        self.assertAlmostEqual(large_risk, 0.5, places=6)

    def test_admission_threshold(self):
        s = make_scheduler(threshold=0.1)
        results, admitted = s.schedule(
            [candidate("big", 1000)], now=0, exposed_jobs=EXPOSED
        )
        self.assertEqual(results[0]["decision"], "DEFER")
        self.assertIn("Marginal risk", results[0]["reason"])
        self.assertEqual(admitted, [])
        self.assertNotIn("big", s.reservations)

    def test_permissive_threshold_allows_admission(self):
        s = make_scheduler(threshold=0.6)
        results, admitted = s.schedule(
            [candidate("big", 1000)], now=0, exposed_jobs=EXPOSED
        )
        self.assertEqual(results[0]["decision"], "ADMIT")
        self.assertGreater(results[0]["marginal_risk"], 0.4)
        self.assertEqual(len(admitted), 1)


if __name__ == "__main__":
    unittest.main()

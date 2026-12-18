"""Unit tests for the RFDS equations, reservations and placement.

Run from the repository root with:
    .venv/bin/python -m unittest discover -s tests -v
"""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from admission import AdmissionController
from rfds_integrated import RFDSScheduler
from rfds_node_capacity import NodeCapacityChecker


class FakePredictor:
    def predict(self, task_type, instance_num, plan_cpu, plan_mem):
        return {"p50": 10.0, "p80": 20.0, "p90": 30.0}


class FakeCDF:
    """Deterministic CDF: F(t) = 1 when t >= 2*p50, else 0."""

    def cdf(self, runtime, p50, task_type=None):
        return 1.0 if float(runtime) >= 2.0 * float(p50) else 0.0

    def quantile(self, tau, p50, task_type=None):
        return 2.0 * float(p50)

    def node_metrics(self, deadline, now, p50, task_type,
                     feasible_nodes, tau=0.90, conformal=False):
        q_tau = self.quantile(tau, p50, task_type)
        results = []
        for node in feasible_nodes:
            available = float(deadline) - float(now) - float(node["start_delay"])
            risk = 0.0 if available >= q_tau else 1.0
            results.append({
                "node": node["node"],
                "start_delay": float(node["start_delay"]),
                "risk": risk,
                "slack": available - q_tau,
                "available_runtime": available,
            })
        return {
            "risk": min(r["risk"] for r in results),
            "risk_node": min(results, key=lambda r: r["risk"])["node"],
            "slack": max(r["slack"] for r in results),
            "slack_node": max(results, key=lambda r: r["slack"])["node"],
            "quantile_runtime": q_tau,
            "node_results": results,
        }


def make_scheduler(cpu=1000.0, mem=1.0, weights=None, lambda_fairness=1.0):
    s = RFDSScheduler.__new__(RFDSScheduler)
    s.cpu_capacity = float(cpu)
    s.mem_capacity = float(mem)
    s.tenant_weights = dict(weights or {"A": 1.0, "B": 1.0})
    s.lambda_fairness = float(lambda_fairness)
    s.tenant_usage = {t: {"cpu": 0.0, "mem": 0.0} for t in s.tenant_weights}
    s.active_usage = {t: {"cpu": 0.0, "mem": 0.0} for t in s.tenant_weights}
    s.reservations = {}
    s._active_jobs = set()
    s._lock = threading.RLock()
    s.dominant_share_seconds = {t: 0.0 for t in s.tenant_weights}
    s._last_fairness_time = 0.0
    s.predictor = FakePredictor()
    s.admission = AdmissionController()
    s.runtime_cdf = FakeCDF()
    s.runtime_tau = 0.90
    s.use_conformal = False
    s.marginal_risk_threshold = None
    return s


def job(job_id, tenant="A", cpu=10, mem=0.1, deadline=100, **extra):
    data = {
        "job_id": job_id,
        "tenant": tenant,
        "task_type": 1,
        "instance_num": 1,
        "plan_cpu": cpu,
        "plan_mem": mem,
        "deadline": deadline,
    }
    data.update(extra)
    return data


class EquationTests(unittest.TestCase):
    def test_eq2_weighted_service_and_jain(self):
        s = make_scheduler(weights={"A": 1.0, "B": 2.0})
        s.dominant_share_seconds = {"A": 1.0, "B": 2.0}
        self.assertAlmostEqual(
            s.weighted_service_value("A"), s.weighted_service_value("B")
        )
        self.assertAlmostEqual(s.jain_fairness_index(), 1.0)

        # The same service split is unfair when weights are unequal.
        s.dominant_share_seconds = {"A": 3.0, "B": 1.0}
        self.assertNotAlmostEqual(s.jain_fairness_index(), 1.0, places=6)

        # With equal weights a 3:1 service split gives Jain = 0.8.
        s.tenant_weights = {"A": 1.0, "B": 1.0}
        s.dominant_share_seconds = {"A": 3.0, "B": 1.0}
        self.assertAlmostEqual(s.jain_fairness_index(), 0.8, places=6)

    def test_eq3_min_risk_and_eq4_slack(self):
        s = make_scheduler()
        nodes = [
            {"node": "n1", "start_delay": 0.0},
            {"node": "n2", "start_delay": 5.0},
        ]
        metrics = s.runtime_cdf.node_metrics(
            deadline=100, now=0, p50=10, task_type=1,
            feasible_nodes=nodes
        )
        self.assertEqual(metrics["risk"], 0.0)
        self.assertEqual(metrics["slack"], 80.0)
        self.assertEqual(metrics["slack_node"], "n1")
        self.assertEqual(metrics["quantile_runtime"], 20.0)

    def test_eq4_reject_when_quantile_exceeds_runtime(self):
        s = make_scheduler()
        j = job("tight", cpu=1, mem=0.01, deadline=15,
                feasible_nodes=[{"node": "n1", "start_delay": 0.0}])
        results, admitted = s.schedule([j])
        self.assertEqual(results[0]["decision"], "REJECT")
        self.assertEqual(results[0]["eq34_status"], "calculated")
        self.assertLess(results[0]["eq4_slack"], 0)
        self.assertEqual(admitted, [])

    def test_eq5_priority_uses_risk_and_deficit(self):
        s = make_scheduler()
        s.dominant_share_seconds = {"A": 0.0, "B": 1.0}
        # B already received service; A has the larger fairness deficit.
        j1 = job("j1", "A", feasible_nodes=[
            {"node": "n1", "start_delay": 0.0}
        ])
        j2 = job("j2", "B", feasible_nodes=[
            {"node": "n1", "start_delay": 0.0}
        ])
        ranked = s.rank_jobs([j1, j2])
        self.assertEqual(ranked[0]["job"]["job_id"], "j1")
        for item in ranked:
            self.assertAlmostEqual(
                item["priority_score"],
                item["risk_probability"] + item["fairness_deficit"],
                places=9
            )
            self.assertEqual(item["risk_source"], "eq3_empirical_cdf")

    def test_eq5_without_nodes_uses_labelled_binary_proxy(self):
        s = make_scheduler()
        ranked = s.rank_jobs([job("p1")])
        self.assertEqual(ranked[0]["risk_source"], "p90_binary_proxy")
        self.assertEqual(ranked[0]["risk_probability"], 0.0)
        self.assertEqual(
            ranked[0]["deadline_urgency"], 1.0
        )

    def test_dynamic_fairness_within_batch(self):
        s = make_scheduler(cpu=100, mem=1.0)
        j1 = job("d1", "A", cpu=60, mem=0.1)
        j2 = job("d2", "A", cpu=60, mem=0.1)
        results, admitted = s.schedule([j1, j2])
        by_id = {r["job_id"]: r for r in results}
        self.assertEqual(len(admitted), 1)
        # Reserved-but-not-running resources update the resource share, so
        # the later candidate sees the larger dominant share of tenant A.
        self.assertAlmostEqual(by_id["d1"]["fairness"], 0.0)
        self.assertAlmostEqual(by_id["d2"]["fairness"], 0.6)
        # Eq (5)'s deficit is based on dominant-share-seconds (delivered
        # service), which does not change until a Pod actually runs.
        self.assertAlmostEqual(by_id["d1"]["fairness_deficit"], 1.0)
        self.assertAlmostEqual(by_id["d2"]["fairness_deficit"], 1.0)


class ReservationTests(unittest.TestCase):
    def test_idempotent_release_by_job_id(self):
        s = make_scheduler(cpu=100, mem=1.0)
        s.schedule([job("r1", cpu=40, mem=0.1)])
        self.assertTrue(s.has_reservation("r1"))
        self.assertTrue(s.release_reservation("r1"))
        self.assertFalse(s.release_reservation("r1"))
        self.assertEqual(s.tenant_usage["A"], {"cpu": 0.0, "mem": 0.0})

    def test_concurrent_schedule_never_overcommits(self):
        s = make_scheduler(cpu=100, mem=1.0)
        jobs = [
            job(f"c{i}", tenant="A" if i % 2 else "B", cpu=60, mem=0.1)
            for i in range(8)
        ]

        def run(_):
            results, _ = s.schedule(jobs)
            return sum(r["decision"] == "ADMIT" for r in results)

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(run, range(8)))

        admitted_total = sum(outcomes)
        self.assertLessEqual(admitted_total, 1)
        cpu_used = sum(v["cpu"] for v in s.tenant_usage.values())
        self.assertLessEqual(cpu_used, 100.0)
        self.assertEqual(len(s.reservations), admitted_total)

    def test_active_usage_is_idempotent_per_job(self):
        s = make_scheduler()
        with patch("rfds_integrated.time.monotonic",
                   side_effect=[0.0, 5.0, 10.0, 15.0]):
            s.start_active_usage("A", 1000, 0.5, job_id="run1")
            s.start_active_usage("A", 1000, 0.5, job_id="run1")
            s.stop_active_usage("A", 1000, 0.5, job_id="run1")
            s.stop_active_usage("A", 1000, 0.5, job_id="run1")
        # The duplicate start adds no usage, but the job remains active
        # until the first stop, covering two 5-second intervals.
        self.assertAlmostEqual(s.dominant_share_seconds["A"], 10.0)

    def test_input_validation(self):
        s = make_scheduler()
        with self.assertRaises(ValueError):
            s.schedule([{"job_id": "bad"}])
        with self.assertRaises(ValueError):
            s.schedule([job("neg", cpu=-1)])
        with self.assertRaises(ValueError):
            s.schedule([job("nan", mem=float("nan"))])
        with self.assertRaises(ValueError):
            s.schedule([job("a"), job("a")])
        with self.assertRaises(ValueError):
            s.schedule([job("nodes", feasible_nodes=[
                {"node": "n1"}
            ])])


class NodeCapacityTests(unittest.TestCase):
    @staticmethod
    def fake_checker():
        node = lambda name, cpu, mem: SimpleNamespace(
            metadata=SimpleNamespace(name=name),
            status=SimpleNamespace(
                conditions=[SimpleNamespace(type="Ready", status="True")],
                allocatable={"cpu": cpu, "memory": mem}
            )
        )
        nodes = [node("n1", "2", "4Gi"), node("n2", "2", "4Gi")]
        core = SimpleNamespace(
            list_node=lambda: SimpleNamespace(items=nodes),
            list_pod_for_all_namespaces=lambda: SimpleNamespace(items=[])
        )
        with patch("rfds_node_capacity.config.load_kube_config"), \
             patch("rfds_node_capacity.client.CoreV1Api", return_value=core):
            checker = NodeCapacityChecker(
                delay_log="validation/does-not-exist.csv"
            )
        return checker

    def test_eq6_score_and_atomic_distinct_nodes(self):
        checker = self.fake_checker()
        feasible = checker.feasible_nodes(100, 400)
        self.assertEqual(len(feasible), 2)
        expected = (1900 / 2000) - (4096 - 400) / 4096
        self.assertAlmostEqual(feasible[0]["eq6_score"], expected, places=6)
        self.assertFalse(feasible[0]["start_delay_measured"])
        self.assertEqual(feasible[0]["start_delay"], 0.0)

        n1, _, _ = checker.select_and_reserve("a", 100, 400)
        n2, _, _ = checker.select_and_reserve("b", 100, 400)
        self.assertNotEqual(n1, n2)
        self.assertTrue(checker.release("a"))
        self.assertFalse(checker.release("a"))


class ManifestTests(unittest.TestCase):
    def test_job_manifest_has_node_selector_and_requests(self):
        from rfds_concurrent_dispatch import make_jobs, make_k8s_job
        jobs = make_jobs(2, 7, 1000, 60)
        body = make_k8s_job(jobs[0], "kind-worker2")
        pod = body.spec.template.spec
        self.assertEqual(
            pod.node_selector, {"kubernetes.io/hostname": "kind-worker2"}
        )
        container = pod.containers[0]
        self.assertEqual(
            container.resources.requests,
            {"cpu": "100m", "memory": "399Mi"}
        )
        self.assertEqual(container.resources.limits,
                         container.resources.requests)


if __name__ == "__main__":
    unittest.main()

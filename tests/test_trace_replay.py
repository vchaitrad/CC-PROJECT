"""Tests for the documented 102-job trace-replay reconstruction."""

import unittest

from validation.trace_replay import (
    NODE_CPU_M, NODES, cpu_utilization, jain, load_workload,
    percentile, policy_key, simulate,
)


class FakePredictor:
    def predict(self, task_type, instance_num, plan_cpu, plan_mem):
        return {"p50": 5.0, "p80": 8.0, "p90": 10.0}


def synthetic_jobs():
    return [
        {
            "job_id": f"s{i}", "index": i, "arrival": 0.0,
            "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
            "cpu_m": 300.0, "mem_mib": 128.0,
            "actual_seconds": float(2 + i), "estimate": float(10 - i),
            "p50": 5.0, "p90": float(10 - i),
            "deadline": float(20 + i),
        }
        for i in range(4)
    ]


class MathTests(unittest.TestCase):
    def test_jain(self):
        self.assertAlmostEqual(jain([1, 1]), 1.0)
        self.assertAlmostEqual(jain([3, 1]), 0.8, places=6)
        self.assertEqual(jain([]), 0.0)

    def test_percentile_nearest_rank(self):
        values = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        self.assertEqual(percentile(values, 0.9), 9.0)
        self.assertEqual(percentile([], 0.9), 0.0)

    def test_cpu_utilization(self):
        jobs = [{"actual_seconds": 10.0, "cpu_m": 500.0}]
        expected = 10.0 * 500.0 / (50.0 * NODES * NODE_CPU_M)
        self.assertAlmostEqual(cpu_utilization(jobs, 50.0), expected)
        self.assertEqual(cpu_utilization(jobs, 0.0), 0.0)


class OrderingTests(unittest.TestCase):
    def test_baseline_orderings(self):
        jobs = synthetic_jobs()
        arrived = sorted(jobs, key=lambda j: policy_key("fcfs", j, {}))
        by_deadline = sorted(jobs, key=lambda j: policy_key("edf", j, {}))
        by_slack = sorted(jobs, key=lambda j: policy_key("lst", j, {}))
        self.assertEqual([j["job_id"] for j in arrived], ["s0", "s1", "s2", "s3"])
        self.assertEqual([j["job_id"] for j in by_deadline], ["s0", "s1", "s2", "s3"])
        # LST uses deadline - estimate: 10, 12, 14, 16 for these jobs.
        self.assertEqual([j["job_id"] for j in by_slack], ["s0", "s1", "s2", "s3"])

    def test_rfds_priority_uses_risk_and_deficit(self):
        jobs = synthetic_jobs()
        service = {"tenant-A": 0.0, "tenant-B": 5.0}
        key = policy_key("rfds", jobs[0], service)
        target = 0.5
        actual = 0.0
        deficit = (target - actual) / target
        self.assertAlmostEqual(key[0], -(0.0 + deficit))


class WorkloadTests(unittest.TestCase):
    def test_load_derives_deadline_and_tenant(self):
        jobs = load_workload(4, 2.0, predictor=FakePredictor())
        self.assertEqual(len(jobs), 4)
        self.assertEqual(jobs[0]["tenant"], "tenant-A")
        self.assertEqual(jobs[1]["tenant"], "tenant-B")
        self.assertAlmostEqual(jobs[0]["estimate"], 10.0)
        self.assertAlmostEqual(jobs[0]["deadline"], 20.0)

    def test_simulation_never_exceeds_capacity(self):
        jobs = load_workload(12, 2.0, predictor=FakePredictor())
        completed, metrics = simulate(jobs, "fcfs")
        self.assertEqual(len(completed), len(jobs))
        self.assertEqual(metrics["jobs"], len(jobs))

        events = []
        for job in completed:
            events.append((job["start"], 1, job["cpu_m"], job["mem_mib"]))
            events.append((job["completion"], -1, job["cpu_m"], job["mem_mib"]))
        events.sort(key=lambda e: (e[0], e[1]))

        cpu = mem = 0.0
        for _, delta, job_cpu, job_mem in events:
            cpu += delta * job_cpu
            mem += delta * job_mem
            self.assertLessEqual(cpu, NODES * NODE_CPU_M + 1e-9)
            self.assertLessEqual(mem, NODES * 2048.0 + 1e-9)

    def test_metrics_are_bounded(self):
        jobs = load_workload(12, 2.0, predictor=FakePredictor())
        _, metrics = simulate(jobs, "edf")
        self.assertGreaterEqual(metrics["deadline_miss_ratio"], 0.0)
        self.assertLessEqual(metrics["deadline_miss_ratio"], 1.0)
        self.assertGreaterEqual(metrics["cpu_utilization"], 0.0)
        self.assertLessEqual(metrics["cpu_utilization"], 1.0)
        self.assertGreaterEqual(metrics["tenant_jain_fairness"], 0.0)
        self.assertLessEqual(metrics["tenant_jain_fairness"], 1.0)


if __name__ == "__main__":
    unittest.main()

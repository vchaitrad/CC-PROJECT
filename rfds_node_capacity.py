"""Kubernetes node capacity inspection and Eq. (6) placement.

The checker keeps a small, process-local reservation registry so that two
concurrent dispatch decisions cannot both bind a Job to the same free CPU
and memory.  Reservations are job-scoped and idempotent to release.

Eq. (6): score(n) = (cpu_free - req_cpu) / cpu_total
                    - (mem_free - req_mem) / mem_total
The feasible node with the minimum score is selected.
"""

import csv
import math
import statistics
import threading
from pathlib import Path

from kubernetes import client, config

DEFAULT_DELAY_LOG = Path("validation/node_start_delay.csv")


class StartDelayEstimator:
    """Estimate a node's PodScheduled delay from genuine telemetry only.

    If the telemetry file does not exist or has no rows for a node, the
    estimator returns 0.0 with ``measured=False``.  No delay is invented.
    """

    def __init__(self, csv_path=DEFAULT_DELAY_LOG):
        self.csv_path = Path(csv_path)
        self.rows = []
        if self.csv_path.exists():
            with self.csv_path.open(newline="") as handle:
                for row in csv.DictReader(handle):
                    try:
                        delay = float(row["start_delay_seconds"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if math.isfinite(delay) and delay >= 0:
                        self.rows.append({
                            "node": row.get("node", ""),
                            "delay": delay
                        })

    def estimate(self, node=None):
        values = [
            r["delay"] for r in self.rows
            if node is None or r["node"] == node
        ]
        if not values:
            return 0.0, False
        return float(statistics.mean(values)), True


class NodeCapacityChecker:
    def __init__(self, delay_log=DEFAULT_DELAY_LOG):
        try:
            config.load_kube_config()
        except Exception:
            config.load_incluster_config()

        self.core = client.CoreV1Api()
        self.delay_estimator = StartDelayEstimator(delay_log)
        self._lock = threading.RLock()
        self.reservations = {}

    @staticmethod
    def cpu_millicores(value):
        value = str(value)
        if value.endswith("m"):
            return float(value[:-1])
        return float(value) * 1000

    @staticmethod
    def memory_mib(value):
        value = str(value)
        units = {
            "Ki": 1 / 1024,
            "Mi": 1,
            "Gi": 1024,
            "Ti": 1024 * 1024,
            "K": 1 / 1000,
            "M": 1,
            "G": 1000,
        }
        for suffix, factor in units.items():
            if value.endswith(suffix):
                return float(value[:-len(suffix)]) * factor
        return float(value) / (1024 * 1024)

    def node_snapshot(self, respect_reservations=True):
        nodes = self.core.list_node().items
        pods = self.core.list_pod_for_all_namespaces().items
        snapshot = []

        for node in nodes:
            if not any(
                condition.type == "Ready" and condition.status == "True"
                for condition in (node.status.conditions or [])
            ):
                continue

            alloc = node.status.allocatable
            cpu_total = self.cpu_millicores(alloc["cpu"])
            mem_total = self.memory_mib(alloc["memory"])

            cpu_used = 0.0
            mem_used = 0.0

            for pod in pods:
                if pod.spec.node_name != node.metadata.name:
                    continue
                if pod.status.phase in ("Succeeded", "Failed"):
                    continue

                app_cpu = 0.0
                app_mem = 0.0

                for container in pod.spec.containers or []:
                    requests = (
                        container.resources.requests or {}
                    ) if container.resources else {}
                    app_cpu += self.cpu_millicores(
                        requests.get("cpu", "0")
                    )
                    app_mem += self.memory_mib(
                        requests.get("memory", "0")
                    )

                # Init containers run sequentially: the maximum request
                # dominates the sum of regular application containers.
                init_cpu = 0.0
                init_mem = 0.0

                for container in pod.spec.init_containers or []:
                    requests = (
                        container.resources.requests or {}
                    ) if container.resources else {}
                    init_cpu = max(
                        init_cpu,
                        self.cpu_millicores(requests.get("cpu", "0"))
                    )
                    init_mem = max(
                        init_mem,
                        self.memory_mib(requests.get("memory", "0"))
                    )

                cpu_used += max(app_cpu, init_cpu)
                mem_used += max(app_mem, init_mem)

            if respect_reservations:
                with self._lock:
                    for reservation in self.reservations.values():
                        if reservation["node"] != node.metadata.name:
                            continue
                        cpu_used += reservation["cpu"]
                        mem_used += reservation["mem"]

            snapshot.append({
                "node": node.metadata.name,
                "cpu_total": cpu_total,
                "mem_total": mem_total,
                "cpu_free": max(0, cpu_total - cpu_used),
                "mem_free": max(0, mem_total - mem_used),
            })

        return snapshot

    def feasible_nodes(self, cpu_m, memory_mib, cpu_only=False):
        """Every Ready node that fits, scored by Eq. (6).

        Each returned node carries an explicit ``start_delay`` for Eq. (3)
        and Eq. (4).  It comes from real telemetry when available and is
        0.0 (with ``start_delay_measured=False``) otherwise.

        When ``cpu_only`` is True, Eq. (6) uses CPU residual only
        (score = (cpu_free - req_cpu) / cpu_total), dropping the memory
        residual term.  This is an ablation mode; default behaviour
        (cpu_only=False) uses the full CPU-memory Eq. (6).
        Feasibility still requires both CPU and memory to fit.
        """
        cpu_m = float(cpu_m)
        memory_mib = float(memory_mib)
        if cpu_m < 0 or memory_mib < 0:
            raise ValueError("Resource requests must be non-negative")

        snapshot = self.node_snapshot(respect_reservations=True)
        feasible = []

        for node in snapshot:
            cpu_total = float(node["cpu_total"])
            mem_total = float(node["mem_total"])
            if cpu_total <= 0 or mem_total <= 0:
                continue
            if (
                float(node["cpu_free"]) >= cpu_m
                and float(node["mem_free"]) >= memory_mib
            ):
                cpu_residual = (
                    float(node["cpu_free"]) - cpu_m
                ) / cpu_total
                if cpu_only:
                    eq6_score = cpu_residual
                else:
                    mem_residual = (
                        float(node["mem_free"]) - memory_mib
                    ) / mem_total
                    eq6_score = cpu_residual - mem_residual
                delay, measured = self.delay_estimator.estimate(
                    node["node"]
                )

                feasible.append({
                    **node,
                    "eq6_score": eq6_score,
                    "start_delay": delay,
                    "start_delay_measured": measured,
                    "eq6_cpu_only": cpu_only,
                })

        return feasible

    def can_fit(self, cpu_m, memory_mib, cpu_only=False):
        """Backward-compatible check: no reservation is made."""
        feasible = self.feasible_nodes(cpu_m, memory_mib, cpu_only=cpu_only)
        if not feasible:
            return False, None, self.node_snapshot()

        selected = min(
            feasible, key=lambda n: (n["eq6_score"], n["node"])
        )
        return True, selected["node"], self.node_snapshot()

    def select_and_reserve(self, job_id, cpu_m, memory_mib, cpu_only=False):
        """Atomically pick an Eq. (6) node and hold its resources.

        Returns ``(node, score, snapshot)``.  ``node`` is None when no
        feasible node exists.  Safe to retry with the same job_id.

        When ``cpu_only`` is True, Eq. (6) uses CPU residual only.
        """
        cpu_m = float(cpu_m)
        memory_mib = float(memory_mib)

        with self._lock:
            if job_id in self.reservations:
                existing = self.reservations[job_id]
                return (
                    existing["node"],
                    existing["score"],
                    self.node_snapshot(respect_reservations=True),
                )

            feasible = self.feasible_nodes(
                cpu_m, memory_mib, cpu_only=cpu_only
            )
            if not feasible:
                return None, None, self.node_snapshot(
                    respect_reservations=True
                )

            selected = min(
                feasible, key=lambda n: (n["eq6_score"], n["node"])
            )
            self.reservations[job_id] = {
                "node": selected["node"],
                "cpu": cpu_m,
                "mem": memory_mib,
                "score": float(selected["eq6_score"]),
            }
            return (
                selected["node"],
                float(selected["eq6_score"]),
                self.node_snapshot(respect_reservations=True),
            )

    def release(self, job_id):
        """Idempotently release a node reservation."""
        with self._lock:
            return self.reservations.pop(job_id, None) is not None

    def reserved_node(self, job_id):
        with self._lock:
            reservation = self.reservations.get(job_id)
            return reservation["node"] if reservation else None


if __name__ == "__main__":
    checker = NodeCapacityChecker()
    for node in checker.node_snapshot():
        print(
            f'{node["node"]}: '
            f'free CPU={node["cpu_free"]:.0f}m, '
            f'free memory={node["mem_free"]:.0f}Mi'
        )

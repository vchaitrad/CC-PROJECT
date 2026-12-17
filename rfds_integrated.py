from pathlib import Path
import time

from models.alibaba_quantile_predictor import AlibabaQuantilePredictor
from admission import AdmissionController
from models.runtime_cdf import RuntimeResidualCDF


class RFDSScheduler:
    """
    RFDS scheduler.
    CPU: millicores.
    Memory: GiB.
    """

    def __init__(
        self,
        cpu_capacity=4000,
        mem_capacity=5.32,
        tenant_weights=None,
        lambda_fairness=1.0,
        runtime_cdf_path="validation/alibaba_holdout_predictions.csv",
        runtime_tau=0.90
    ):
        self.predictor = AlibabaQuantilePredictor()
        self.admission = AdmissionController()
        self.runtime_cdf = RuntimeResidualCDF(runtime_cdf_path)
        self.runtime_tau = float(runtime_tau)
        if not 0 < self.runtime_tau < 1:
            raise ValueError('runtime_tau must be between 0 and 1')

        self.cpu_capacity = float(cpu_capacity)
        self.mem_capacity = float(mem_capacity)

        self.tenant_usage = {}

        # Equal weights by default; configure explicitly for weighted tenants.
        self.tenant_weights = dict(tenant_weights or {})
        self.lambda_fairness = float(lambda_fairness)

        # Reserved resources are used for admission, not fairness accounting.
        self.active_usage = {}

        # Cumulative active dominant-share-seconds.
        self.dominant_share_seconds = {
            tenant: 0.0 for tenant in self.tenant_weights
        }
        self._last_fairness_time = time.monotonic()

    def predict(self, job):
        values = self.predictor.predict(
            job["task_type"],
            job["instance_num"],
            job["plan_cpu"],
            job["plan_mem"]
        )

        return {
            50: values["p50"],
            80: values["p80"],
            90: values["p90"]
        }

    def fairness_share(self, tenant):
        current = self.tenant_usage.get(
            tenant, {"cpu": 0.0, "mem": 0.0}
        )

        return max(
            current["cpu"] / self.cpu_capacity,
            current["mem"] / self.mem_capacity
        )

    def register_tenant(self, tenant, weight=1.0):
        if tenant not in self.tenant_weights:
            self.tenant_weights[tenant] = float(weight)
        if self.tenant_weights[tenant] <= 0:
            raise ValueError("Tenant weights must be positive.")
        self.dominant_share_seconds.setdefault(tenant, 0.0)
        self.tenant_usage.setdefault(tenant, {"cpu": 0.0, "mem": 0.0})
        self.active_usage.setdefault(tenant, {"cpu": 0.0, "mem": 0.0})

    def _advance_fairness_clock(self, now=None):
        """Integrate active dominant resource share over elapsed seconds."""
        current_time = time.monotonic() if now is None else float(now)
        elapsed = current_time - self._last_fairness_time

        if elapsed < 0:
            raise ValueError("Fairness clock cannot move backwards.")

        if elapsed > 0:
            for tenant, usage in self.active_usage.items():
                dominant_share = max(
                    usage["cpu"] / self.cpu_capacity,
                    usage["mem"] / self.mem_capacity
                )
                self.dominant_share_seconds[tenant] = (
                    self.dominant_share_seconds.get(tenant, 0.0)
                    + dominant_share * elapsed
                )

        self._last_fairness_time = current_time

    def start_active_usage(self, tenant, cpu, mem):
        """Begin fairness accounting when a Pod enters Running."""
        self.register_tenant(tenant)
        self._advance_fairness_clock()
        usage = self.active_usage[tenant]
        usage["cpu"] += float(cpu)
        usage["mem"] += float(mem)

    def stop_active_usage(self, tenant, cpu, mem):
        """Stop fairness accounting when a Pod becomes terminal."""
        self._advance_fairness_clock()
        usage = self.active_usage.get(tenant)
        if usage is None:
            return
        usage["cpu"] = max(0.0, usage["cpu"] - float(cpu))
        usage["mem"] = max(0.0, usage["mem"] - float(mem))

    def actual_service_share(self, tenant):
        total = sum(self.dominant_share_seconds.values())
        if total <= 0:
            return 0.0
        return self.dominant_share_seconds.get(tenant, 0.0) / total

    def weighted_service_value(self, tenant):
        """Eq. (2): x_u = S_u / (w_u * sum_v(S_v))."""
        self.register_tenant(tenant)
        total = sum(self.dominant_share_seconds.values())
        if total <= 0:
            return 0.0
        return (
            self.dominant_share_seconds.get(tenant, 0.0)
            / (self.tenant_weights[tenant] * total)
        )

    def jain_fairness_index(self, tenants=None):
        """Jain index calculated from weighted Eq. (2) service values."""
        selected = (
            list(tenants)
            if tenants is not None
            else list(self.tenant_weights)
        )
        if not selected:
            return 0.0

        values = [self.weighted_service_value(t) for t in selected]
        denominator = len(values) * sum(v * v for v in values)
        if denominator <= 0:
            return 0.0
        return sum(values) ** 2 / denominator

    def target_service_share(self, tenant):
        self.register_tenant(tenant)
        total_weight = sum(self.tenant_weights.values())
        return self.tenant_weights[tenant] / total_weight

    def fairness_deficit(self, tenant):
        """Paper Eq. (5): clipped normalized target-minus-actual service."""
        target = self.target_service_share(tenant)
        actual = self.actual_service_share(tenant)

        if target <= 0:
            return 0.0

        deficit = (target - actual) / target
        return max(-1.0, min(1.0, deficit))

    @staticmethod
    def p90_miss_proxy(p90, slack):
        """Return 1 if P90 runtime exceeds slack, otherwise 0.

        This is a quantile-based risk indicator, NOT a calibrated probability.
        """
        return 1.0 if float(p90) > float(slack) else 0.0

    def schedule(self, jobs, now=0):
        for job in jobs:
            self.register_tenant(job["tenant"])

        self._advance_fairness_clock()

        total_cpu = sum(v["cpu"] for v in self.tenant_usage.values())
        total_mem = sum(v["mem"] for v in self.tenant_usage.values())

        available_cpu = max(0.0, self.cpu_capacity - total_cpu)
        available_mem = max(0.0, self.mem_capacity - total_mem)

        candidates = []

        for index, job in enumerate(jobs):
            pred = self.predict(job)
            slack = float(job["deadline"]) - float(now)

            node_metrics = None
            if "feasible_nodes" in job:
                node_metrics = self.runtime_cdf.node_metrics(
                    deadline=job["deadline"],
                    now=now,
                    p50=pred[50],
                    task_type=job["task_type"],
                    feasible_nodes=job["feasible_nodes"],
                    tau=self.runtime_tau
                )

            risk_probability = (
                node_metrics["risk"]
                if node_metrics is not None
                else self.p90_miss_proxy(pred[90], slack)
            )

            candidates.append({
                "index": index,
                "job": job,
                "pred": pred,
                "slack": slack,
                "node_metrics": node_metrics,
                "risk_probability": risk_probability,
                "fairness": self.fairness_share(job["tenant"]),
                "fairness_deficit": self.fairness_deficit(job["tenant"]),
                "p90_miss_proxy": risk_probability,
            })

        # Paper Eq. (5) structure:
        # P_i = rho_i + lambda * fairness_deficit_u
        # rho_i currently uses a binary P90 miss proxy, not a probability.
        for item in candidates:
            item["deadline_urgency"] = (
                1.0 - item["p90_miss_proxy"]
            )
            item["priority_score"] = (
                item["p90_miss_proxy"]
                + self.lambda_fairness * item["fairness_deficit"]
            )

        # Higher risk/fairness-deficit priority is considered first.
        candidates.sort(key=lambda x: (
            -x["priority_score"], x["index"]
        ))

        results = []
        admitted = []

        for item in candidates:
            job = item["job"]
            pred = item["pred"]

            cpu = float(job["plan_cpu"])
            mem = float(job["plan_mem"])

            node_metrics = item["node_metrics"]
            runtime_allowance = None
            risk_probability = None

            if node_metrics is not None:
                risk_probability = node_metrics["risk"]
                slack_node = next(
                    n for n in node_metrics["node_results"]
                    if n["node"] == node_metrics["slack_node"]
                )
                runtime_allowance = slack_node["available_runtime"]

            decision = self.admission.decide(
                p50=pred[50],
                p90=pred[90],
                deadline=job["deadline"],
                now=now,
                requested_cpu=cpu,
                requested_mem=mem,
                available_cpu=available_cpu,
                available_mem=available_mem,
                slack_override=runtime_allowance,
                risk_probability=risk_probability,
                quantile_runtime=(
                    node_metrics["quantile_runtime"]
                    if node_metrics is not None else None
                )
            )

            result = {
                "job_id": job["job_id"],
                "tenant": job["tenant"],
                "p50": pred[50],
                "p80": pred[80],
                "p90": pred[90],
                "risk": decision.risk,
                "decision": decision.decision,
                "reason": decision.reason,
                "slack": decision.slack,
                "fairness": self.fairness_share(job["tenant"]),
                "priority_score": item["priority_score"],
                "deadline_urgency": item["deadline_urgency"],
                "p90_miss_proxy": item["p90_miss_proxy"],
                "eq3_risk_probability": (
                    node_metrics["risk"] if node_metrics else None
                ),
                "eq3_best_node": (
                    node_metrics["risk_node"] if node_metrics else None
                ),
                "eq4_slack": (
                    node_metrics["slack"] if node_metrics else None
                ),
                "eq4_slack_node": (
                    node_metrics["slack_node"] if node_metrics else None
                ),
                "eq34_status": (
                    "calculated"
                    if node_metrics is not None
                    else "unavailable_no_node_delay_data"
                ),
                "fairness_deficit": item["fairness_deficit"],
                "actual_service_share": self.actual_service_share(job["tenant"]),
                "target_service_share": self.target_service_share(job["tenant"]),
            }

            results.append((item["index"], result))

            if decision.decision == "ADMIT":
                available_cpu -= cpu
                available_mem -= mem

                usage = self.tenant_usage.setdefault(
                    job["tenant"], {"cpu": 0.0, "mem": 0.0}
                )
                usage["cpu"] += cpu
                usage["mem"] += mem

                admitted.append(result)

        results.sort(key=lambda x: x[0])

        return [r for _, r in results], admitted

    def record_usage(self, tenant, cpu, mem):
        self.register_tenant(tenant)
        self._advance_fairness_clock()

        usage = self.tenant_usage.setdefault(
            tenant, {"cpu": 0.0, "mem": 0.0}
        )
        usage["cpu"] += float(cpu)
        usage["mem"] += float(mem)

    def release_usage(self, tenant, cpu, mem):
        self._advance_fairness_clock()
        usage = self.tenant_usage.get(tenant)

        if usage is None:
            return

        usage["cpu"] = max(0.0, usage["cpu"] - float(cpu))
        usage["mem"] = max(0.0, usage["mem"] - float(mem))


if __name__ == "__main__":
    scheduler = RFDSScheduler()

    print("RFDS scheduler loaded successfully.")
    print("Quantile models:", [50, 80, 90])
    print("CPU capacity:", scheduler.cpu_capacity, "millicores")
    print("Memory capacity:", scheduler.mem_capacity, "GiB")

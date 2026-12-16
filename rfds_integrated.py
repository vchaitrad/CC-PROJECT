from pathlib import Path

from models.alibaba_quantile_predictor import AlibabaQuantilePredictor
from admission import AdmissionController


class RFDSScheduler:
    """
    RFDS scheduler.
    CPU: millicores.
    Memory: GiB.
    """

    def __init__(self, cpu_capacity=4000, mem_capacity=5.32):
        self.predictor = AlibabaQuantilePredictor()
        self.admission = AdmissionController()

        self.cpu_capacity = float(cpu_capacity)
        self.mem_capacity = float(mem_capacity)

        self.tenant_usage = {}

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

    def schedule(self, jobs, now=0):
        total_cpu = sum(v["cpu"] for v in self.tenant_usage.values())
        total_mem = sum(v["mem"] for v in self.tenant_usage.values())

        available_cpu = max(0.0, self.cpu_capacity - total_cpu)
        available_mem = max(0.0, self.mem_capacity - total_mem)

        candidates = []

        for index, job in enumerate(jobs):
            candidates.append({
                "index": index,
                "job": job,
                "pred": self.predict(job),
                "slack": float(job["deadline"]) - float(now),
                "fairness": self.fairness_share(job["tenant"]),
            })

        # Combined fairness and deadline urgency priority
        max_fairness = max(
            (item["fairness"] for item in candidates),
            default=0.0
        )

        for item in candidates:
            slack = item["slack"]
            p90 = item["pred"][90]

            # Normalize tenant dominant resource share
            fairness_norm = (
                item["fairness"] / max_fairness
                if max_fairness > 0 else 0.0
            )

            # P90-based deadline urgency (bounded between 0 and 1)
            if slack <= 0:
                deadline_urgency = 1.0
            else:
                deadline_urgency = min(1.0, max(0.0, p90 / slack))

            # Lower score is scheduled first
            item["priority_score"] = (
                0.5 * fairness_norm
                + 0.5 * (1.0 - deadline_urgency)
            )

            item["deadline_urgency"] = deadline_urgency

        candidates.sort(key=lambda x: (
            x["priority_score"], x["index"]
        ))

        results = []
        admitted = []

        for item in candidates:
            job = item["job"]
            pred = item["pred"]

            cpu = float(job["plan_cpu"])
            mem = float(job["plan_mem"])

            decision = self.admission.decide(
                p50=pred[50],
                p90=pred[90],
                deadline=job["deadline"],
                now=now,
                requested_cpu=cpu,
                requested_mem=mem,
                available_cpu=available_cpu,
                available_mem=available_mem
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
        usage = self.tenant_usage.setdefault(
            tenant, {"cpu": 0.0, "mem": 0.0}
        )
        usage["cpu"] += float(cpu)
        usage["mem"] += float(mem)

    def release_usage(self, tenant, cpu, mem):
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

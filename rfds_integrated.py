"""RFDS scheduler: Eq (1)-(5) of the RFDS research design.

CPU is expressed in millicores and memory in GiB.  A single scheduler
instance owns all reservation accounting; every public mutating method is
guarded by a re-entrant lock so concurrent submissions cannot overcommit.
"""

import math
import threading
import time
import warnings

from models.alibaba_quantile_predictor import AlibabaQuantilePredictor
from admission import AdmissionController
from models.runtime_cdf import RuntimeResidualCDF


_REQUIRED_JOB_FIELDS = (
    "job_id", "tenant", "task_type", "instance_num",
    "plan_cpu", "plan_mem", "deadline"
)


class RFDSScheduler:
    """Risk-Aware Fair Deadline Scheduler (research prototype).

    Equations implemented here:
      Eq (1) runtime quantiles via ``AlibabaQuantilePredictor`` and the
             empirical residual CDF in ``models/runtime_cdf.py``.
      Eq (2) weighted service x_u = S_u / (w_u * sum_v S_v).
      Eq (3) rho_i = min_n [1 - F_i(d_i - now - start_delay_n)].
      Eq (4) sigma_i(n) = d_i - now - start_delay_n - q_tau.
      Eq (5) P_i = rho_i + lambda * fairness_deficit_u.
      Eq (6) node placement is delegated to ``rfds_node_capacity.py``.
    """

    def __init__(
        self,
        cpu_capacity=4000,
        mem_capacity=5.32,
        tenant_weights=None,
        lambda_fairness=1.0,
        runtime_cdf_path="validation/alibaba_holdout_predictions.csv",
        runtime_tau=0.90,
        use_conformal=False,
        marginal_risk_threshold=None
    ):
        self.predictor = AlibabaQuantilePredictor()
        self.admission = AdmissionController()
        self.runtime_cdf = RuntimeResidualCDF(runtime_cdf_path)
        self.runtime_tau = float(runtime_tau)
        if not 0 < self.runtime_tau < 1:
            raise ValueError("runtime_tau must be between 0 and 1")
        self.use_conformal = bool(use_conformal)
        self.marginal_risk_threshold = (
            None if marginal_risk_threshold is None
            else float(marginal_risk_threshold)
        )
        if self.marginal_risk_threshold is not None and not (
            0 <= self.marginal_risk_threshold <= 1
        ):
            raise ValueError("marginal_risk_threshold must be in [0, 1]")

        self.cpu_capacity = float(cpu_capacity)
        self.mem_capacity = float(mem_capacity)
        if not (math.isfinite(self.cpu_capacity) and self.cpu_capacity > 0):
            raise ValueError("cpu_capacity must be positive and finite")
        if not (math.isfinite(self.mem_capacity) and self.mem_capacity > 0):
            raise ValueError("mem_capacity must be positive and finite")

        self.tenant_usage = {}

        # Equal weights by default; configure explicitly for weighted tenants.
        self.tenant_weights = dict(tenant_weights or {})
        self.lambda_fairness = float(lambda_fairness)
        if not math.isfinite(self.lambda_fairness) or self.lambda_fairness < 0:
            raise ValueError("lambda_fairness must be non-negative and finite")

        # Reserved resources are used for admission, not fairness accounting.
        self.active_usage = {}

        # Job-scoped, idempotent reservation ledger (Eq admission lifecycle).
        self.reservations = {}
        self._active_jobs = set()
        self._lock = threading.RLock()

        # Cumulative active dominant-share-seconds; Eq (2) service S_u.
        self.dominant_share_seconds = {
            tenant: 0.0 for tenant in self.tenant_weights
        }
        self._last_fairness_time = time.monotonic()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _ensure_state(self):
        """Support instances built by tests via ``__new__`` as well."""
        if not hasattr(self, "reservations"):
            self.reservations = {}
        if not hasattr(self, "_active_jobs"):
            self._active_jobs = set()
        if not hasattr(self, "_lock"):
            self._lock = threading.RLock()

    @staticmethod
    def _finite_number(value, name):
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be numeric") from exc
        if not math.isfinite(number):
            raise ValueError(f"{name} must be finite")
        return number

    def _validate_job(self, job):
        if not isinstance(job, dict):
            raise ValueError("Each job must be a dictionary")
        missing = [k for k in _REQUIRED_JOB_FIELDS if k not in job]
        if missing:
            raise ValueError(f"Job is missing required fields: {missing}")

        tenant = str(job["tenant"])
        if not tenant:
            raise ValueError("Job tenant must be a non-empty string")
        if not str(job["job_id"]):
            raise ValueError("Job ID must be a non-empty string")

        cpu = self._finite_number(job["plan_cpu"], "plan_cpu")
        mem = self._finite_number(job["plan_mem"], "plan_mem")
        deadline = self._finite_number(job["deadline"], "deadline")
        if cpu < 0 or mem < 0:
            raise ValueError("Resource requests must be non-negative")
        if deadline <= 0:
            raise ValueError("Job deadline must be positive")
        self._finite_number(job["instance_num"], "instance_num")
        return cpu, mem, deadline

    def _node_metrics_for(self, job, pred, now):
        """Compute Eq (3) and Eq (4) from explicit per-node start delays."""
        supplied = job.get("node_metrics")
        if supplied is not None:
            return supplied

        nodes = job.get("feasible_nodes")
        if not nodes:
            return None

        for node in nodes:
            if "start_delay" not in node:
                raise ValueError(
                    "Every feasible node must provide an explicit "
                    "start_delay (measured or deliberately zero); "
                    "Eq (3)/Eq (4) cannot be computed otherwise."
                )

        return self.runtime_cdf.node_metrics(
            deadline=self._finite_number(job["deadline"], "deadline"),
            now=self._finite_number(now, "now"),
            p50=pred[50],
            task_type=job["task_type"],
            feasible_nodes=nodes,
            tau=self.runtime_tau,
            conformal=self.use_conformal
        )

    def _admission_node_data(self, job, node_metrics):
        """Return (risk, slack_override, quantile_runtime, node_name).

        Eq (3) takes the minimum miss probability over feasible nodes while
        Eq (4) is evaluated on the node that Eq (6) actually selected.  When
        no node was selected, the maximum-slack node is used for Eq (4), as
        in the original prototype.
        """
        if node_metrics is None:
            return None, None, None, None

        risk = node_metrics["risk"]
        chosen = job.get("selected_node")
        results = node_metrics["node_results"]

        if chosen is not None:
            node = next(
                (n for n in results if n["node"] == chosen),
                None
            )
            if node is None:
                raise ValueError(
                    f"selected_node {chosen!r} is not in feasible_nodes"
                )
        else:
            node = next(
                n for n in results
                if n["node"] == node_metrics["slack_node"]
            )

        return (
            risk,
            node["available_runtime"],
            node_metrics["quantile_runtime"],
            node["node"]
        )

    def _marginal_risk(self, item, exposed_jobs, now):
        """Extra miss probability imposed on already admitted jobs.

        Approximation (documented in IMPLEMENTATION.md): a candidate using
        a fraction f = max(cpu/C, mem/M) of cluster capacity delays each
        exposed job by delta = f * P50_runtime.  The marginal risk is the
        mean increase in 1 - F_j(available_runtime_j) over exposed jobs.
        This is not a schedulability guarantee.
        """
        if not exposed_jobs:
            return 0.0

        job = item["job"]
        fraction = min(
            1.0,
            max(
                self._finite_number(job["plan_cpu"], "plan_cpu")
                / self.cpu_capacity,
                self._finite_number(job["plan_mem"], "plan_mem")
                / self.mem_capacity
            )
        )
        delta = fraction * item["pred"][50]

        increases = []
        for exposed in exposed_jobs:
            p50 = float(exposed["p50"])
            if p50 <= 0:
                continue
            available = (
                self._finite_number(exposed["deadline"], "deadline")
                - now
                - float(exposed.get("start_delay", 0.0))
            )
            before = 1.0 - self.runtime_cdf.cdf(
                available, p50, exposed.get("task_type")
            )
            after = 1.0 - self.runtime_cdf.cdf(
                available - delta, p50, exposed.get("task_type")
            )
            increases.append(max(0.0, after - before))

        if not increases:
            return 0.0
        return min(1.0, sum(increases) / len(increases))

    # ------------------------------------------------------------------
    # Tenant and fairness accounting
    # ------------------------------------------------------------------
    def forecast(self, job):
        values = self.predictor.predict(
            job["task_type"],
            job["instance_num"],
            job["plan_cpu"],
            job["plan_mem"]
        )

        return {50: values["p50"], 80: values["p80"], 90: values["p90"]}

    # Older call sites used ``predict``; keep the alias working.
    predict = forecast

    def fairness_share(self, tenant):
        current = self.tenant_usage.get(
            tenant, {"cpu": 0.0, "mem": 0.0}
        )
        return max(
            current["cpu"] / self.cpu_capacity,
            current["mem"] / self.mem_capacity
        )

    def register_tenant(self, tenant, weight=1.0):
        self._ensure_state()
        tenant = str(tenant)
        if tenant not in self.tenant_weights:
            self.tenant_weights[tenant] = self._finite_number(weight, "weight")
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

    def start_active_usage(self, tenant, cpu, mem, job_id=None):
        """Begin fairness accounting when a Pod enters Running."""
        self._ensure_state()
        self.register_tenant(tenant)
        with self._lock:
            self._advance_fairness_clock()
            if job_id is not None:
                if job_id in self._active_jobs:
                    return
                self._active_jobs.add(job_id)
            usage = self.active_usage[tenant]
            usage["cpu"] += self._finite_number(cpu, "cpu")
            usage["mem"] += self._finite_number(mem, "mem")

    def stop_active_usage(self, tenant, cpu, mem, job_id=None):
        """Stop fairness accounting when a Pod becomes terminal."""
        self._ensure_state()
        with self._lock:
            self._advance_fairness_clock()
            if job_id is not None:
                if job_id not in self._active_jobs:
                    return
                self._active_jobs.discard(job_id)
            usage = self.active_usage.get(tenant)
            if usage is None:
                return
            usage["cpu"] = max(0.0, usage["cpu"] - self._finite_number(cpu, "cpu"))
            usage["mem"] = max(0.0, usage["mem"] - self._finite_number(mem, "mem"))

    def actual_service_share(self, tenant):
        self._ensure_state()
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
        """Weighted Jain index computed from Eq. (2) service values."""
        self._ensure_state()
        selected = list(tenants) if tenants is not None else list(self.tenant_weights)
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
        """Eq. (5) fairness term: clipped normalized target-minus-actual."""
        target = self.target_service_share(tenant)
        actual = self.actual_service_share(tenant)
        if target <= 0:
            return 0.0
        deficit = (target - actual) / target
        return max(-1.0, min(1.0, deficit))

    @staticmethod
    def p90_miss_proxy(p90, slack):
        """Binary risk indicator: 1 when P90 exceeds slack, else 0.

        This is used only when no empirical node data is available.  It is
        NOT a calibrated probability and is reported as such.
        """
        return 1.0 if float(p90) > float(slack) else 0.0

    # ------------------------------------------------------------------
    # Ranking and admission (Eq 3, 4, 5)
    # ------------------------------------------------------------------
    def rank_jobs(self, jobs, now=0):
        """Rank jobs with Eq. (5) without reserving any resources.

        ``priority_score = rho_i + lambda * fairness_deficit_u`` where rho_i
        is the empirical Eq. (3) miss probability when per-node start delays
        are supplied, and a clearly-labelled binary P90 proxy otherwise.
        """
        self._ensure_state()
        now = self._finite_number(now, "now")

        if not jobs:
            return []

        for job in jobs:
            cpu, mem, _ = self._validate_job(job)
            if cpu < 0 or mem < 0:
                raise ValueError("Resource requests must be non-negative")

        ids = [str(j["job_id"]) for j in jobs]
        if len(set(ids)) != len(ids):
            raise ValueError("Job IDs within one decision batch must be unique")

        with self._lock:
            for job in jobs:
                self.register_tenant(job["tenant"])
            self._advance_fairness_clock()

            candidates = []
            for index, job in enumerate(jobs):
                pred = self.forecast(job)
                slack = self._finite_number(job["deadline"], "deadline") - now
                node_metrics = self._node_metrics_for(job, pred, now)

                if node_metrics is not None:
                    risk = node_metrics["risk"]
                    risk_source = "eq3_empirical_cdf"
                else:
                    risk = self.p90_miss_proxy(pred[90], slack)
                    risk_source = "p90_binary_proxy"

                deficit = self.fairness_deficit(job["tenant"])
                candidates.append({
                    "index": index,
                    "job": job,
                    "pred": pred,
                    "slack": slack,
                    "node_metrics": node_metrics,
                    "risk_probability": risk,
                    "risk_source": risk_source,
                    "p90_miss_proxy": self.p90_miss_proxy(pred[90], slack),
                    "fairness": self.fairness_share(job["tenant"]),
                    "fairness_deficit": deficit,
                    "deadline_urgency": 1.0 - risk,
                    "priority_score": (
                        risk + self.lambda_fairness * deficit
                    ),
                })

            # Higher risk / larger fairness deficit is considered first.
            candidates.sort(key=lambda x: (-x["priority_score"], x["index"]))
            return candidates

    def _refresh_deficits(self, candidates):
        """Recompute Eq. (5) after an in-batch admission (dynamic fairness)."""
        for item in candidates:
            tenant = item["job"]["tenant"]
            item["fairness"] = self.fairness_share(tenant)
            item["fairness_deficit"] = self.fairness_deficit(tenant)
            item["priority_score"] = (
                item["risk_probability"]
                + self.lambda_fairness * item["fairness_deficit"]
            )
        candidates.sort(key=lambda x: (-x["priority_score"], x["index"]))

    def schedule(self, jobs, now=0, exposed_jobs=None):
        """Rank, admit and reserve jobs atomically.

        ``exposed_jobs`` are admitted jobs whose start is still pending;
        their extra miss risk is evaluated before admitting a candidate.
        Returns ``(results, admitted)`` in input order.
        """
        self._ensure_state()
        now = self._finite_number(now, "now")

        with self._lock:
            candidates = self.rank_jobs(jobs, now=now)

            total_cpu = sum(v["cpu"] for v in self.tenant_usage.values())
            total_mem = sum(v["mem"] for v in self.tenant_usage.values())
            available_cpu = max(0.0, self.cpu_capacity - total_cpu)
            available_mem = max(0.0, self.mem_capacity - total_mem)

            results = []
            admitted = []
            remaining = list(candidates)

            while remaining:
                item = remaining.pop(0)
                job = item["job"]
                pred = item["pred"]
                cpu = self._finite_number(job["plan_cpu"], "plan_cpu")
                mem = self._finite_number(job["plan_mem"], "plan_mem")

                risk, slack_override, quantile_runtime, node = (
                    self._admission_node_data(job, item["node_metrics"])
                )
                marginal_risk = self._marginal_risk(
                    item, exposed_jobs or [], now
                )

                decision = self.admission.decide(
                    p50=pred[50],
                    p90=pred[90],
                    deadline=job["deadline"],
                    now=now,
                    requested_cpu=cpu,
                    requested_mem=mem,
                    available_cpu=available_cpu,
                    available_mem=available_mem,
                    slack_override=slack_override,
                    risk_probability=risk,
                    quantile_runtime=quantile_runtime,
                    marginal_risk=marginal_risk,
                    marginal_threshold=self.marginal_risk_threshold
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
                    "fairness": item["fairness"],
                    "priority_score": item["priority_score"],
                    "deadline_urgency": item["deadline_urgency"],
                    "p90_miss_proxy": item["p90_miss_proxy"],
                    "risk_probability": item["risk_probability"],
                    "risk_source": item["risk_source"],
                    "eq3_risk_probability": risk,
                    "eq3_best_node": (
                        item["node_metrics"]["risk_node"]
                        if item["node_metrics"] else None
                    ),
                    "eq4_slack": (
                        item["node_metrics"]["slack"]
                        if item["node_metrics"] else None
                    ),
                    "eq4_slack_node": (
                        item["node_metrics"]["slack_node"]
                        if item["node_metrics"] else None
                    ),
                    "eq4_selected_node": node,
                    "eq4_quantile_source": (
                        "conformal" if self.use_conformal else "empirical"
                    ),
                    "marginal_risk": marginal_risk,
                    "eq34_status": (
                        "calculated" if item["node_metrics"] is not None
                        else "unavailable_no_node_delay_data"
                    ),
                    "fairness_deficit": item["fairness_deficit"],
                    "actual_service_share": self.actual_service_share(
                        job["tenant"]
                    ),
                    "target_service_share": self.target_service_share(
                        job["tenant"]
                    ),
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
                    self.reservations[job["job_id"]] = {
                        "tenant": job["tenant"],
                        "cpu": cpu,
                        "mem": mem
                    }
                    admitted.append(result)
                    # Dynamic Eq (5): later jobs see the tenant usage that
                    # earlier admissions in the same batch just consumed.
                    self._refresh_deficits(remaining)

            results.sort(key=lambda x: x[0])
            return [r for _, r in results], admitted

    # ------------------------------------------------------------------
    # Reservation lifecycle (job scoped, idempotent)
    # ------------------------------------------------------------------
    def release_reservation(self, job_id):
        """Release exactly one job's reservation; safe to call repeatedly."""
        self._ensure_state()
        with self._lock:
            reservation = self.reservations.pop(job_id, None)
            if reservation is None:
                return False
            usage = self.tenant_usage.get(reservation["tenant"])
            if usage is not None:
                usage["cpu"] = max(0.0, usage["cpu"] - reservation["cpu"])
                usage["mem"] = max(0.0, usage["mem"] - reservation["mem"])
            return True

    def has_reservation(self, job_id):
        self._ensure_state()
        return job_id in self.reservations

    def release_usage(self, tenant, cpu, mem, job_id=None):
        """Backward-compatible release wrapper.

        Prefer ``release_reservation(job_id)``: tenant+amount releases are
        ambiguous when a tenant has several concurrent jobs.
        """
        self._ensure_state()
        if job_id is not None:
            return self.release_reservation(job_id)

        with self._lock:
            for key, reservation in list(self.reservations.items()):
                if (
                    reservation["tenant"] == tenant
                    and abs(reservation["cpu"] - float(cpu)) < 1e-9
                    and abs(reservation["mem"] - float(mem)) < 1e-9
                ):
                    return self.release_reservation(key)

            warnings.warn(
                "release_usage() found no matching reservation; tenant "
                "accounting was not changed. Use release_reservation(job_id).",
                RuntimeWarning,
                stacklevel=2
            )
            return False

    def record_usage(self, tenant, cpu, mem, job_id=None):
        """Deprecated compatibility shim.

        ``schedule()`` already reserves admitted jobs.  Calling this for the
        same job must not double-count it.
        """
        self._ensure_state()
        if job_id is not None and self.has_reservation(job_id):
            return
        warnings.warn(
            "record_usage() is deprecated; schedule() reserves resources.",
            DeprecationWarning,
            stacklevel=2
        )
        with self._lock:
            self.register_tenant(tenant)
            self._advance_fairness_clock()
            usage = self.tenant_usage.setdefault(
                tenant, {"cpu": 0.0, "mem": 0.0}
            )
            usage["cpu"] += self._finite_number(cpu, "cpu")
            usage["mem"] += self._finite_number(mem, "mem")


if __name__ == "__main__":
    scheduler = RFDSScheduler()
    print("RFDS scheduler loaded successfully.")
    print("Quantile models:", [50, 80, 90])
    print("CPU capacity:", scheduler.cpu_capacity, "millicores")
    print("Memory capacity:", scheduler.mem_capacity, "GiB")

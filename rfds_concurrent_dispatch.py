"""Concurrent RFDS dispatcher with Eq (3)-(6), telemetry and cleanup.

Submits genuine Kubernetes Jobs, ranks queued jobs by Eq (5), computes
Eq (3)/Eq (4) from per-node start delays, places with Eq (6), and records
only measured scheduling/execution telemetry.
"""

import argparse
import csv
import random
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rfds_integrated import RFDSScheduler
from rfds_node_capacity import NodeCapacityChecker

# Prometheus metrics (optional, started when --metrics-port > 0)
try:
    from validation.prometheus_metrics import metrics
except ImportError:
    metrics = None

NAMESPACE = "rfds-validation"
MAX_CONCURRENT = 3
POLL_SECONDS = 1
TIMEOUT_SECONDS = 240
NO_PROGRESS_SECONDS = 180

SCHEDULING_LOG = Path("validation/node_start_delay.csv")
JOB_TELEMETRY = Path("results/k8s_job_telemetry.csv")
FAIRNESS_LOG = Path("results/k8s_fairness_timeseries.csv")
RUN_LOG = Path("results/k8s_experiment_runs.csv")

SCHEDULING_FIELDS = [
    "job_id", "tenant", "node", "submitted_at", "scheduled_at",
    "start_delay_seconds"
]
TELEMETRY_FIELDS = [
    "run_id", "job_id", "tenant", "decision", "risk_source",
    "risk_probability", "priority_score", "eq3_risk_probability",
    "eq3_best_node", "eq4_slack", "eq4_selected_node",
    "eq4_quantile_source", "marginal_risk", "eq6_node",
    "eq6_score", "cpu_request_m", "mem_request_mib", "work_units",
    "submitted_at", "scheduled_at", "start_delay_seconds",
    "container_started_at", "container_finished_at", "execution_seconds",
    "finished_at_relative", "deadline", "deadline_met", "result",
    "ablation_mode", "cpu_only", "no_admission"
]
FAIRNESS_FIELDS = [
    "run_id", "elapsed_seconds", "tenant", "dominant_share_seconds",
    "active_service_share", "weighted_service_value", "jain_index"
]
RUN_FIELDS = [
    "run_id", "created_at", "jobs", "seed", "work_units",
    "submitted", "completed", "failed", "deferred", "rejected",
    "timed_out", "deadlines_met", "mean_start_delay_seconds",
    "mean_execution_seconds", "final_jain_index", "ablation_mode"
]


def ensure_header(path, fieldnames):
    """Rewrite an existing CSV header when the schema changes.

    Older rows are preserved; new columns are filled with empty strings.
    This keeps genuine historical telemetry usable after a schema change.
    """
    if not path.exists():
        return
    with path.open(newline="") as handle:
        rows = list(csv.reader(handle))
    if not rows or rows[0] == fieldnames:
        return

    old_header = rows[0]
    migrated = []
    for values in rows[1:]:
        values = values + [""] * (len(old_header) - len(values))
        record = dict(zip(old_header, values))
        migrated.append({key: record.get(key, "") for key in fieldnames})
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(migrated)


def append_csv(path, fieldnames, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    ensure_header(path, fieldnames)
    write_header = not path.exists()
    with path.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()
        writer.writerow(row)


def make_jobs(count, seed, work_units, deadline_base):
    rng = random.Random(seed)
    jobs = []
    for i in range(count):
        jobs.append({
            "job_id": f"rfds-eq-{i:02d}-{uuid.uuid4().hex[:6]}",
            "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
            "task_type": 1,
            "instance_num": 1,
            "plan_cpu": 100,
            "plan_mem": 0.39,
            "deadline": float(deadline_base + i * 10),
            "work_units": work_units,
        })
    return jobs


def make_k8s_job(job, selected_node=None):
    cpu = int(job["plan_cpu"])
    memory_mi = int(round(job["plan_mem"] * 1024))
    units = int(job.get("work_units", 1_000_000))
    code = (
        "import hashlib,time\n"
        f"n={units}\n"
        "digest=b'rfds'\n"
        "for i in range(n):\n"
        "    digest=hashlib.sha256(digest+i.to_bytes(4,'little')).digest()\n"
    )

    container = client.V1Container(
        name="work",
        image="python:3.11-slim",
        image_pull_policy="IfNotPresent",
        command=["python", "-c", code],
        resources=client.V1ResourceRequirements(
            requests={"cpu": f"{cpu}m", "memory": f"{memory_mi}Mi"},
            limits={"cpu": f"{cpu}m", "memory": f"{memory_mi}Mi"}
        )
    )

    return client.V1Job(
        metadata=client.V1ObjectMeta(
            name=job["job_id"],
            namespace=NAMESPACE,
            labels={
                "managed-by": "rfds",
                "rfds-tenant": job["tenant"].lower()
            }
        ),
        spec=client.V1JobSpec(
            backoff_limit=0,
            active_deadline_seconds=TIMEOUT_SECONDS,
            template=client.V1PodTemplateSpec(
                metadata=client.V1ObjectMeta(
                    labels={
                        "app": "rfds",
                        "rfds-job-id": job["job_id"]
                    }
                ),
                spec=client.V1PodSpec(
                    restart_policy="Never",
                    containers=[container],
                    node_selector=(
                        {"kubernetes.io/hostname": selected_node}
                        if selected_node else None
                    )
                )
            )
        )
    )


def job_state(batch, name):
    current = batch.read_namespaced_job(name, NAMESPACE)
    status = current.status
    if (status.succeeded or 0) > 0:
        return "COMPLETE"
    if (status.failed or 0) > 0:
        return "FAILED"
    return None


def container_times(pod):
    for status in pod.status.container_statuses or []:
        terminated = status.state.terminated if status.state else None
        if terminated is not None:
            return terminated.started_at, terminated.finished_at
    return None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--work-units", type=int, default=1_000_000)
    parser.add_argument("--deadline-base", type=int, default=90)
    parser.add_argument("--max-concurrent", type=int, default=MAX_CONCURRENT)
    parser.add_argument(
        "--conformal", action="store_true",
        help="use conformal Eq(4) runtime bounds instead of raw quantiles"
    )
    parser.add_argument(
        "--marginal-risk-threshold", type=float, default=None,
        help="DEFER a candidate whose marginal risk exceeds this value"
    )
    parser.add_argument(
        "--cpu-only", action="store_true",
        help="Ablation: Eq(6) placement uses CPU residual only, ignoring memory"
    )
    parser.add_argument(
        "--no-admission", action="store_true",
        help="Ablation: bypass scheduler.schedule() admission; admit all "
        "jobs that have a feasible node (no REJECT/DEFER from admission)"
    )
    parser.add_argument(
        "--metrics-port", type=int, default=9091,
        help="Port for Prometheus metrics HTTP endpoint (0 to disable)"
    )
    args = parser.parse_args()

    config.load_kube_config()
    batch = client.BatchV1Api()
    core = client.CoreV1Api()

    # Start Prometheus metrics endpoint if requested.
    metrics_server = None
    if args.metrics_port > 0:
        from validation.prometheus_metrics import metrics
        metrics_server = metrics.start()
        print("Prometheus metrics endpoint on port", args.metrics_port)

    run_id = f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:4]}"
    run_created_at = datetime.now(timezone.utc).isoformat()
    scheduler = RFDSScheduler(
        use_conformal=args.conformal,
        marginal_risk_threshold=args.marginal_risk_threshold
    )
    node_checker = NodeCapacityChecker()

    pending = make_jobs(args.jobs, args.seed, args.work_units, args.deadline_base)
    batch_start = time.monotonic()

    running = {}
    completed = set()
    failed = set()
    submitted = set()
    deferred = 0
    rejected = 0
    timed_out = 0
    deadlines_met = 0
    start_delays = []
    execution_seconds = []

    def record_fairness(elapsed):
        jain = scheduler.jain_fairness_index()
        for tenant in sorted(scheduler.tenant_weights):
            append_csv(FAIRNESS_LOG, FAIRNESS_FIELDS, {
                "run_id": run_id,
                "elapsed_seconds": round(elapsed, 3),
                "tenant": tenant,
                "dominant_share_seconds": round(
                    scheduler.dominant_share_seconds.get(tenant, 0.0), 6
                ),
                "active_service_share": round(
                    scheduler.actual_service_share(tenant), 6
                ),
                "weighted_service_value": round(
                    scheduler.weighted_service_value(tenant), 6
                ),
                "jain_index": round(jain, 6),
            })

    def start_accounting(name, entry):
        if not entry["accounting_started"]:
            scheduler.start_active_usage(
                entry["job"]["tenant"],
                entry["job"]["plan_cpu"],
                entry["job"]["plan_mem"],
                job_id=name
            )
            entry["accounting_started"] = True

    def stop_accounting(name, entry):
        if entry["accounting_started"]:
            scheduler.stop_active_usage(
                entry["job"]["tenant"],
                entry["job"]["plan_cpu"],
                entry["job"]["plan_mem"],
                job_id=name
            )
            entry["accounting_started"] = False

    def poll_one(name, entry):
        job = entry["job"]

        try:
            state = job_state(batch, name)
            job_missing = False
        except ApiException as exc:
            if exc.status != 404:
                raise
            state = None
            job_missing = True

        pods = core.list_namespaced_pod(
            namespace=NAMESPACE,
            label_selector=f"rfds-job-id={name}"
        ).items
        phases = [pod.status.phase for pod in pods if pod.status]
        any_running = "Running" in phases

        if not entry["scheduling_recorded"]:
            for pod in pods:
                scheduled = next(
                    (
                        condition for condition
                        in (pod.status.conditions or [])
                        if condition.type == "PodScheduled"
                        and condition.status == "True"
                        and condition.last_transition_time is not None
                    ),
                    None
                )
                if scheduled is None or not pod.spec.node_name:
                    continue

                submitted_at = entry["submitted_at_utc"]
                delay = (
                    scheduled.last_transition_time - submitted_at
                ).total_seconds()
                if delay < 0:
                    continue

                entry["scheduled_at"] = scheduled.last_transition_time
                entry["node"] = pod.spec.node_name
                entry["start_delay_seconds"] = delay
                if metrics:
                    metrics.observe_scheduling_latency(delay)
                append_csv(SCHEDULING_LOG, SCHEDULING_FIELDS, {
                    "job_id": name,
                    "tenant": job["tenant"],
                    "node": pod.spec.node_name,
                    "submitted_at": submitted_at.isoformat(),
                    "scheduled_at": scheduled.last_transition_time.isoformat(),
                    "start_delay_seconds": round(delay, 6)
                })
                entry["scheduling_recorded"] = True
                break

        if any_running:
            start_accounting(name, entry)

        all_pods_terminal = (
            not phases or all(p in ("Succeeded", "Failed") for p in phases)
        )
        deletion_confirmed = (
            entry["deletion_requested"] and job_missing and not phases
        )
        terminal = (state in ("COMPLETE", "FAILED") and all_pods_terminal)

        if terminal or deletion_confirmed:
            stop_accounting(name, entry)

            result = "COMPLETE" if state == "COMPLETE" else (
                "FAILED" if state == "FAILED" else "DELETED"
            )
            elapsed = time.monotonic() - batch_start
            met = bool(
                state == "COMPLETE" and elapsed <= float(job["deadline"])
            )

            if state == "COMPLETE":
                completed.add(name)
                if metrics:
                    metrics.inc_jobs_completed(
                        job["tenant"], met_deadline=met
                    )
            else:
                failed.add(name)
                if metrics:
                    metrics.inc_jobs_failed(job["tenant"])
            if met:
                nonlocal_met_increment()

            exec_seconds = ""
            started_at = finished_at = ""
            for pod in pods:
                started, finished = container_times(pod)
                if started is not None:
                    started_at = started.isoformat()
                if finished is not None:
                    finished_at = finished.isoformat()
                if started is not None and finished is not None:
                    exec_seconds = round(
                        (finished - started).total_seconds(), 6
                    )
                    execution_seconds.append(exec_seconds)
                    if metrics:
                        metrics.observe_execution_seconds(exec_seconds)
                    break

            delay = entry["start_delay_seconds"]
            if delay is not None:
                start_delays.append(delay)

            decision = entry["decision"]
            append_csv(JOB_TELEMETRY, TELEMETRY_FIELDS, {
                "run_id": run_id,
                "job_id": name,
                "tenant": job["tenant"],
                "decision": decision["decision"],
                "risk_source": decision["risk_source"],
                "risk_probability": round(decision["risk_probability"], 6),
                "priority_score": round(decision["priority_score"], 6),
                "eq3_risk_probability": (
                    "" if decision["eq3_risk_probability"] is None
                    else round(decision["eq3_risk_probability"], 6)
                ),
                "eq3_best_node": decision["eq3_best_node"] or "",
                "eq4_slack": (
                    "" if decision["eq4_slack"] is None
                    else round(decision["eq4_slack"], 6)
                ),
                "eq4_selected_node": decision["eq4_selected_node"] or "",
                "eq4_quantile_source": decision.get(
                    "eq4_quantile_source", "empirical"
                ),
                "marginal_risk": round(
                    decision.get("marginal_risk", 0.0), 6
                ),
                "eq6_node": entry["selected_node"],
                "ablation_mode": (
                    "cpu_only" if args.cpu_only
                    else "no_admission" if args.no_admission
                    else "marginal_risk" if args.marginal_risk_threshold is not None
                    else "default"
                ),
                "cpu_only": args.cpu_only,
                "no_admission": args.no_admission,
                "eq6_score": round(entry["eq6_score"], 6),
                "cpu_request_m": int(job["plan_cpu"]),
                "mem_request_mib": int(round(job["plan_mem"] * 1024)),
                "work_units": int(job.get("work_units", 0)),
                "submitted_at": entry["submitted_at_utc"].isoformat(),
                "scheduled_at": (
                    entry["scheduled_at"].isoformat()
                    if entry["scheduled_at"] else ""
                ),
                "start_delay_seconds": (
                    "" if delay is None else round(delay, 6)
                ),
                "container_started_at": started_at,
                "container_finished_at": finished_at,
                "execution_seconds": exec_seconds,
                "finished_at_relative": round(elapsed, 3),
                "deadline": job["deadline"],
                "deadline_met": met,
                "result": result
            })

            scheduler.release_reservation(name)
            node_checker.release(name)
            return True

        if (
            not entry["deletion_requested"]
            and time.monotonic() - entry["submitted_at"] > TIMEOUT_SECONDS
        ):
            nonlocal_timed_out_increment()
            try:
                batch.delete_namespaced_job(
                    name, NAMESPACE, propagation_policy="Foreground"
                )
            except ApiException as exc:
                if exc.status != 404:
                    raise
            entry["deletion_requested"] = True

        return False

    # Nonlocal-style counters kept in a mutable dict for clarity.
    counters = {"met": 0, "timed_out": 0}

    def nonlocal_met_increment():
        counters["met"] += 1

    def nonlocal_timed_out_increment():
        counters["timed_out"] += 1

    print("Starting RFDS concurrent dispatch")
    print("Run:", run_id)
    print("Workload:", len(pending), "jobs | seed:", args.seed)
    print("Maximum concurrent jobs:", args.max_concurrent)

    last_progress = time.monotonic()

    try:
        while pending or running:
            for name, entry in list(running.items()):
                if poll_one(name, entry):
                    del running[name]
                    last_progress = time.monotonic()
                    if metrics:
                        metrics.set_running_jobs(len(running))

            record_fairness(time.monotonic() - batch_start)

            while pending and len(running) < args.max_concurrent:
                now = time.monotonic() - batch_start
                for job in pending:
                    job["feasible_nodes"] = node_checker.feasible_nodes(
                        job["plan_cpu"],
                        int(round(job["plan_mem"] * 1024)),
                        cpu_only=args.cpu_only,
                    )

                ranked = scheduler.rank_jobs(pending, now=now)
                chosen = None
                for item in ranked:
                    if item["job"].get("feasible_nodes"):
                        chosen = item
                        break

                if chosen is None:
                    break

                job = chosen["job"]
                name = job["job_id"]
                node, score, _ = node_checker.select_and_reserve(
                    name,
                    job["plan_cpu"],
                    int(round(job["plan_mem"] * 1024)),
                    cpu_only=args.cpu_only,
                )
                if node is None:
                    break

                job["selected_node"] = node
                # Jobs already admitted but not yet running are exposed to
                # the marginal-risk calculation of this candidate.
                exposed = []
                for entry in running.values():
                    if entry["accounting_started"]:
                        continue
                    exposed.append({
                        "deadline": entry["job"]["deadline"],
                        "task_type": entry["job"]["task_type"],
                        "p50": entry["decision"]["p50"],
                        "start_delay": entry["start_delay_estimate"],
                    })

                if args.no_admission:
                    # Ablation: bypass scheduler.schedule() admission.
                    # Admit every job that has a feasible node; no REJECT
                    # or DEFER from admission control.
                    pred = scheduler.forecast(job)
                    slack = float(job["deadline"]) - now
                    decision = {
                        "decision": "ADMIT",
                        "reason": "Admission bypassed (--no-admission)",
                        "risk": "UNKNOWN",
                        "risk_source": "no_admission_ablation",
                        "risk_probability": 0.0,
                        "priority_score": 0.0,
                        "p90_miss_proxy": 0.0,
                        "eq3_risk_probability": None,
                        "eq3_best_node": None,
                        "eq4_slack": slack,
                        "eq4_selected_node": node,
                        "eq4_quantile_source": "no_admission_ablation",
                        "marginal_risk": 0.0,
                        "eq34_status": "no_admission_ablation",
                        "fairness_deficit": 0.0,
                        "p50": pred[50],
                        "p90": pred[90],
                    }
                else:
                    results, admitted = scheduler.schedule(
                        [job], now=now, exposed_jobs=exposed
                    )
                    decision = results[0]

                if decision["decision"] != "ADMIT":
                    node_checker.release(name)
                    pending.remove(job)
                    if decision["decision"] == "DEFER":
                        deferred += 1
                        if metrics:
                            metrics.inc_jobs_deferred(job["tenant"])
                    else:
                        rejected += 1
                        if metrics:
                            metrics.inc_jobs_rejected(job["tenant"])
                    print(name, decision["decision"], decision["reason"])
                    continue

                try:
                    created = batch.create_namespaced_job(
                        NAMESPACE, make_k8s_job(job, node)
                    )
                except ApiException as exc:
                    try:
                        batch.read_namespaced_job(name, NAMESPACE)
                    except ApiException as check:
                        if check.status == 404:
                            scheduler.release_reservation(name)
                            node_checker.release(name)
                            pending.remove(job)
                            rejected += 1
                            if metrics:
                                metrics.inc_jobs_rejected(job["tenant"])
                            print("CREATE FAILED:", name, exc.reason)
                            continue
                    raise RuntimeError(
                        f"Creation state uncertain; reservations retained: {name}"
                    ) from exc

                pending.remove(job)
                submitted.add(name)
                if metrics:
                    metrics.inc_jobs_submitted(job["tenant"])
                    metrics.set_running_jobs(len(running) + 1)
                running[name] = {
                    "job": job,
                    "submitted_at": time.monotonic(),
                    "submitted_at_utc": created.metadata.creation_timestamp,
                    "scheduled_at": None,
                    "start_delay_seconds": None,
                    "node": node,
                    "eq6_score": score,
                    "decision": decision,
                    "selected_node": node,
                    "start_delay_estimate": next(
                        (
                            n["start_delay"] for n in job["feasible_nodes"]
                            if n["node"] == node
                        ),
                        0.0
                    ),
                    "scheduling_recorded": False,
                    "deletion_requested": False,
                    "accounting_started": False,
                }
                print(
                    name, "SUBMITTED",
                    "| Eq5 score:", round(decision["priority_score"], 4),
                    "| risk:", decision["risk_source"],
                    "| Eq6 node:", node,
                    "| Eq4 slack:", decision["eq4_slack"]
                )
                last_progress = time.monotonic()

            if (
                (pending or running)
                and time.monotonic() - last_progress > NO_PROGRESS_SECONDS
            ):
                print("NO PROGRESS: stopping this batch safely.")
                for name in list(running):
                    running[name]["deletion_requested"] = False
                break

            if pending or running:
                time.sleep(POLL_SECONDS)

    except KeyboardInterrupt:
        print("Interrupted: deleting this batch's Jobs before release.")
        for name, entry in list(running.items()):
            try:
                batch.delete_namespaced_job(
                    name, NAMESPACE, propagation_policy="Foreground"
                )
            except ApiException as exc:
                if exc.status != 404:
                    raise
            entry["deletion_requested"] = True

        while running:
            for name, entry in list(running.items()):
                poll_one(name, entry)
                del running[name]
            if running:
                time.sleep(POLL_SECONDS)
        raise

    deadlines_met = counters["met"]
    timed_out = counters["timed_out"]
    mean_delay = (
        sum(start_delays) / len(start_delays) if start_delays else ""
    )
    mean_exec = (
        sum(execution_seconds) / len(execution_seconds)
        if execution_seconds else ""
    )
    append_csv(RUN_LOG, RUN_FIELDS, {
        "run_id": run_id,
        "created_at": run_created_at,
        "jobs": args.jobs,
        "seed": args.seed,
        "work_units": args.work_units,
        "submitted": len(submitted),
        "completed": len(completed),
        "failed": len(failed),
        "deferred": deferred,
        "rejected": rejected,
        "timed_out": timed_out,
        "deadlines_met": deadlines_met,
        "mean_start_delay_seconds": (
            "" if mean_delay == "" else round(mean_delay, 6)
        ),
        "mean_execution_seconds": (
            "" if mean_exec == "" else round(mean_exec, 6)
        ),
        "final_jain_index": round(scheduler.jain_fairness_index(), 6),
        "ablation_mode": (
            "cpu_only" if args.cpu_only
            else "no_admission" if args.no_admission
            else "marginal_risk" if args.marginal_risk_threshold is not None
            else "default"
        ),
    })

    print("\n===== RFDS CONCURRENT RESULTS =====")
    print("Run:", run_id)
    print("Submitted:", len(submitted), "Completed:", len(completed),
          "Failed:", len(failed))
    print("Deadlines met:", deadlines_met, "/", args.jobs)
    print("Deferred:", deferred, "Rejected:", rejected,
          "Timed out:", timed_out)
    print("Resource reservations:", scheduler.reservations)
    print("Node reservations:", node_checker.reservations)
    print("Weighted Jain fairness index:",
          round(scheduler.jain_fairness_index(), 4))
    print("Telemetry:", SCHEDULING_LOG, JOB_TELEMETRY,
          FAIRNESS_LOG, RUN_LOG)


if __name__ == "__main__":
    main()

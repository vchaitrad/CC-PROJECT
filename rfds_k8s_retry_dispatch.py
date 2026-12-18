"""Kubernetes retry validation with job-scoped reservations and Eq (6).

Exercises admission, deferral, node capacity waiting, retry and cleanup.
All reservations are keyed by job_id and released idempotently.
"""

import argparse
import csv
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rfds_integrated import RFDSScheduler
from rfds_node_capacity import NodeCapacityChecker

NAMESPACE = "rfds-validation"
MAX_CONCURRENT = 3
POLL_SECONDS = 1
JOB_TIMEOUT = 120
MAX_RETRIES = 3
NO_PROGRESS_SECONDS = 120
RETRY_LOG = Path("results/k8s_retry_telemetry.csv")
FIELDS = [
    "run_id", "job_id", "tenant", "attempt", "event", "node",
    "reason", "timestamp"
]


def log(run_id, job_id, tenant, attempt, event, node="", reason=""):
    RETRY_LOG.parent.mkdir(parents=True, exist_ok=True)
    header = not RETRY_LOG.exists()
    with RETRY_LOG.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        if header:
            writer.writeheader()
        writer.writerow({
            "run_id": run_id,
            "job_id": job_id,
            "tenant": tenant,
            "attempt": attempt,
            "event": event,
            "node": node,
            "reason": reason,
            "timestamp": datetime.now(timezone.utc).isoformat()
        })


def make_job(job, batch_id, node_name):
    cpu = int(job["plan_cpu"])
    memory = int(round(job["plan_mem"] * 1024))
    units = int(job.get("work_units", 100_000))

    command = (
        ["python", "-c", "raise SystemExit(1)"]
        if job.get("simulate_failure")
        else [
            "python", "-c",
            "import hashlib\n"
            f"d=b'rfds'\n"
            f"for i in range({units}):\n"
            "    d=hashlib.sha256(d+i.to_bytes(4,'little')).digest()\n"
        ]
    )

    container = client.V1Container(
        name="work",
        image="python:3.11-slim",
        image_pull_policy="IfNotPresent",
        command=command,
        resources=client.V1ResourceRequirements(
            requests={"cpu": f"{cpu}m", "memory": f"{memory}Mi"},
            limits={"cpu": f"{cpu}m", "memory": f"{memory}Mi"}
        )
    )

    return client.V1Job(
        metadata=client.V1ObjectMeta(
            name=job["job_id"],
            namespace=NAMESPACE,
            labels={
                "managed-by": "rfds",
                "rfds-batch": batch_id,
                "rfds-tenant": job["tenant"].lower()
            }
        ),
        spec=client.V1JobSpec(
            backoff_limit=0,
            active_deadline_seconds=JOB_TIMEOUT,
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
                        {"kubernetes.io/hostname": node_name}
                        if node_name else None
                    )
                )
            )
        )
    )


def terminal_status(api, name):
    current = api.read_namespaced_job(name, NAMESPACE)
    status = current.status
    if (status.succeeded or 0) > 0:
        return "COMPLETE"
    if (status.failed or 0) > 0:
        return "FAILED"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--seed", type=int, default=12)
    parser.add_argument("--work-units", type=int, default=100_000)
    parser.add_argument("--max-retries", type=int, default=MAX_RETRIES)
    args = parser.parse_args()

    config.load_kube_config()
    batch = client.BatchV1Api()
    run_id = f"retry-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:4]}"
    batch_id = uuid.uuid4().hex[:8]

    # Deliberately constrained capacity exercises DEFER and retry.
    scheduler = RFDSScheduler(cpu_capacity=400, mem_capacity=1.0)
    node_checker = NodeCapacityChecker()

    jobs = [{
        "job_id": f"rfds-retry-{batch_id}-{i}",
        "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
        "task_type": 1,
        "instance_num": 1,
        "plan_cpu": 100,
        "plan_mem": 0.39,
        "deadline": 300,
        "work_units": args.work_units,
        "simulate_failure": i == args.jobs - 1
    } for i in range(args.jobs)]

    results, initially_admitted = scheduler.schedule(jobs)
    decision_by_id = {r["job_id"]: r for r in results}

    pending = deque(
        j for j in jobs
        if decision_by_id[j["job_id"]]["decision"] == "DEFER"
    )
    running = {}
    node_waiting = {}
    attempts = {j["job_id"]: 0 for j in jobs}

    submitted = 0
    completed = 0
    failed = 0
    retry_admitted = 0
    retry_exhausted = 0

    def release(job):
        name = job["job_id"]
        scheduler.release_reservation(name)
        node_checker.release(name)

    def submit(job, node_name):
        nonlocal submitted
        name = job["job_id"]
        try:
            batch.create_namespaced_job(
                NAMESPACE, make_job(job, batch_id, node_name)
            )
            running[name] = {"job": job, "submitted_at": time.monotonic()}
            submitted += 1
            log(run_id, name, job["tenant"], attempts[name],
                "SUBMITTED", node_name)
            return True
        except ApiException as exc:
            try:
                batch.read_namespaced_job(name, NAMESPACE)
            except ApiException as check:
                if check.status == 404:
                    release(job)
                    log(run_id, name, job["tenant"], attempts[name],
                        "CREATE_FAILED", reason=exc.reason)
                    return False
            raise RuntimeError(
                f"Job creation uncertain; reservations retained: {name}"
            ) from exc

    def place(job, reason):
        name = job["job_id"]
        node, _, _ = node_checker.select_and_reserve(
            name, job["plan_cpu"], int(round(job["plan_mem"] * 1024))
        )
        if node is None:
            node_waiting[name] = job
            log(run_id, name, job["tenant"], attempts[name],
                "NODE_WAIT", reason=reason)
            return False
        log(run_id, name, job["tenant"], attempts[name], reason, node)
        return submit(job, node)

    print("Batch:", batch_id, "| run:", run_id)
    print("Initial ADMIT:", len(initially_admitted))
    print("Initial DEFER:", len(pending))

    for result in initially_admitted:
        job = next(j for j in jobs if j["job_id"] == result["job_id"])
        if len(running) < MAX_CONCURRENT:
            place(job, "INITIAL_SUBMIT")
        else:
            node_waiting[job["job_id"]] = job

    last_progress = time.monotonic()

    try:
        while pending or running or node_waiting:
            progress = False

            for name, entry in list(running.items()):
                job = entry["job"]
                try:
                    state = terminal_status(batch, name)
                except ApiException as exc:
                    if exc.status != 404:
                        raise
                    state = "FAILED"

                if state is None:
                    if time.monotonic() - entry["submitted_at"] > JOB_TIMEOUT:
                        try:
                            batch.delete_namespaced_job(
                                name, NAMESPACE,
                                propagation_policy="Foreground"
                            )
                        except ApiException as exc:
                            if exc.status != 404:
                                raise
                        entry["submitted_at"] = time.monotonic() - JOB_TIMEOUT
                    continue

                release(job)
                del running[name]
                progress = True
                log(run_id, name, job["tenant"], attempts[name], state)

                if state == "COMPLETE":
                    completed += 1
                else:
                    failed += 1
                    if (
                        not job.get("simulate_failure")
                        and attempts[name] < args.max_retries
                    ):
                        pending.append(job)
                    else:
                        retry_exhausted += 1

            active_count = len(running)
            for name, job in list(node_waiting.items()):
                if active_count >= MAX_CONCURRENT:
                    break
                if place(job, "NODE_AVAILABLE"):
                    active_count += 1
                    progress = True
                    del node_waiting[name]

            while pending and active_count < MAX_CONCURRENT:
                job = pending.popleft()
                name = job["job_id"]

                if not scheduler.has_reservation(name):
                    _, admitted = scheduler.schedule([job])
                    if not admitted:
                        # Capacity is still held by running jobs.  Wait for
                        # a confirmed release rather than burning an attempt.
                        pending.appendleft(job)
                        log(run_id, name, job["tenant"], attempts[name],
                            "RETRY_WAIT_RESOURCES")
                        break
                    retry_admitted += 1
                    log(run_id, name, job["tenant"], attempts[name],
                        "RETRY_ADMITTED")

                attempts[name] += 1
                if attempts[name] > args.max_retries:
                    retry_exhausted += 1
                    release(job)
                    log(run_id, name, job["tenant"], attempts[name],
                        "RETRY_LIMIT")
                    continue

                if place(job, "RETRY_SUBMIT"):
                    active_count += 1
                    progress = True

            if not progress:
                if time.monotonic() - last_progress > NO_PROGRESS_SECONDS:
                    print("NO PROGRESS: stopping retry loop safely.")
                    break
                time.sleep(POLL_SECONDS)
            else:
                last_progress = time.monotonic()

    except KeyboardInterrupt:
        print("Interrupted: deleting this batch's Jobs before release.")
        for name in list(running):
            try:
                batch.delete_namespaced_job(
                    name, NAMESPACE, propagation_policy="Foreground"
                )
            except ApiException as exc:
                if exc.status != 404:
                    raise
        while running:
            for name, entry in list(running.items()):
                try:
                    terminal_status(batch, name)
                except ApiException:
                    pass
                release(entry["job"])
                del running[name]
        raise

    print("\n===== KUBERNETES RETRY RESULTS =====")
    print("Submitted:", submitted)
    print("Completed:", completed)
    print("Failed:", failed)
    print("Retry admissions:", retry_admitted)
    print("Retry exhausted:", retry_exhausted)
    print("Pending:", len(pending))
    print("Waiting for node capacity:", len(node_waiting))
    print("Scheduler reservations:", scheduler.reservations)
    print("Node reservations:", node_checker.reservations)

    assert not pending
    assert not running
    assert not node_waiting
    assert not scheduler.reservations
    assert not node_checker.reservations
    assert all(
        usage["cpu"] == 0 and usage["mem"] == 0
        for usage in scheduler.tenant_usage.values()
    )
    print("KUBERNETES RETRY TEST: PASS")


if __name__ == "__main__":
    main()

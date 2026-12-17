import time
import uuid
from collections import deque

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rfds_integrated import RFDSScheduler
from rfds_node_capacity import NodeCapacityChecker

NAMESPACE = "rfds-validation"
MAX_CONCURRENT = 3
POLL_SECONDS = 1
JOB_TIMEOUT = 180
MAX_RETRIES = 20


def make_job(job, batch_id, node_name):
    cpu = int(job["plan_cpu"])
    memory = int(round(job["plan_mem"] * 1024))

    command = (
        ["python", "-c", "raise SystemExit(1)"]
        if job.get("simulate_failure")
        else [
            "python", "-c",
            "import hashlib; x=b'x'; "
            "[(hashlib.sha256(x).digest()) for _ in range(10000)]"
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
                "rfds-batch": batch_id
            }
        ),
        spec=client.V1JobSpec(
            backoff_limit=0,
            active_deadline_seconds=JOB_TIMEOUT,
            template=client.V1PodTemplateSpec(
                spec=client.V1PodSpec(
                    restart_policy="Never",
                    node_name=node_name,
                    containers=[container]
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
    config.load_kube_config()
    api = client.BatchV1Api()
    node_checker = NodeCapacityChecker()

    # Deliberately constrained to exercise DEFER and retry.
    scheduler = RFDSScheduler(cpu_capacity=400, mem_capacity=1.0)

    batch_id = uuid.uuid4().hex[:8]

    jobs = [{
        "job_id": f"rfds-retry-{batch_id}-{i}",
        "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
        "task_type": 1,
        "instance_num": 1,
        "plan_cpu": 100,
        "plan_mem": 0.39,
        "deadline": 300,
        "simulate_failure": i == 5
    } for i in range(6)]

    results, initially_admitted = scheduler.schedule(jobs)

    pending = deque(
        j for j in jobs
        if next(r for r in results if r["job_id"] == j["job_id"])
        ["decision"] == "DEFER"
    )

    running = {}
    node_waiting = {}
    released = set()
    attempts = {j["job_id"]: 0 for j in jobs}

    submitted = 0
    completed = 0
    failed = 0
    retry_admitted = 0
    retry_exhausted = 0

    def release_once(job):
        name = job["job_id"]
        if name not in released:
            scheduler.release_usage(
                job["tenant"], job["plan_cpu"], job["plan_mem"]
            )
            released.add(name)
            print("RELEASED:", name)

    def submit(job, node_name):
        nonlocal submitted
        name = job["job_id"]

        try:
            api.create_namespaced_job(
                NAMESPACE, make_job(job, batch_id, node_name)
            )
            running[name] = job
            submitted += 1
            print("SUBMITTED:", name)

        except ApiException as exc:
            try:
                api.read_namespaced_job(name, NAMESPACE)
            except ApiException as check:
                if check.status == 404:
                    release_once(job)
                    print("CREATE FAILED:", name, exc.reason)
                    return
            raise RuntimeError(
                f"Job creation uncertain; reservation retained: {name}"
            ) from exc

    print("Batch:", batch_id)
    print("Initial ADMIT:", len(initially_admitted))
    print("Initial DEFER:", len(pending))

    # Initially admitted jobs already have reservations.
    for result in initially_admitted:
        job = next(
            j for j in jobs if j["job_id"] == result["job_id"]
        )
        if len(running) < MAX_CONCURRENT:
            fits, node_name, _ = node_checker.can_fit(
                int(job["plan_cpu"]),
                int(round(job["plan_mem"] * 1024))
            )
            if fits:
                print("NODE FIT:", job["job_id"], "->", node_name)
                submit(job, node_name)
            else:
                print("NODE CAPACITY WAIT:", job["job_id"])
                node_waiting[job["job_id"]] = job
        else:
            running[f"reserved:{job['job_id']}"] = job

    while pending or running or node_waiting:
        released_this_cycle = False

        # Poll submitted Kubernetes jobs.
        for name, job in list(running.items()):
            if name.startswith("reserved:"):
                continue

            state = terminal_status(api, name)

            if state:
                print(name, state)

                if state == "COMPLETE":
                    completed += 1
                else:
                    failed += 1

                release_once(job)
                released_this_cycle = True
                del running[name]

        # Submit already-reserved jobs when a slot becomes free.
        for key, job in list(running.items()):
            active_count = sum(
                1 for k in running if not k.startswith("reserved:")
            )
            if active_count >= MAX_CONCURRENT:
                break

            if key.startswith("reserved:"):
                fits, node_name, _ = node_checker.can_fit(
                    int(job["plan_cpu"]),
                    int(round(job["plan_mem"] * 1024))
                )
                if fits:
                    del running[key]
                    print("NODE FIT:", job["job_id"], "->", node_name)
                    submit(job, node_name)
                else:
                    del running[key]
                    node_waiting[job["job_id"]] = job
                    print("NODE CAPACITY WAIT:", job["job_id"])

        # Recheck jobs already admitted by RFDS but waiting for node capacity.
        for name, job in list(node_waiting.items()):
            active_count = sum(
                1 for k in running if not k.startswith("reserved:")
            )
            if active_count >= MAX_CONCURRENT:
                break

            fits, node_name, _ = node_checker.can_fit(
                int(job["plan_cpu"]),
                int(round(job["plan_mem"] * 1024))
            )
            if fits:
                del node_waiting[name]
                print("NODE CAPACITY AVAILABLE:", name, "->", node_name)
                submit(job, node_name)

        # Retry only after a confirmed resource release.
        if released_this_cycle:
            pending_count = len(pending)

            for _ in range(pending_count):
                if not pending:
                    break

                active_count = sum(
                    1 for k in running if not k.startswith("reserved:")
                )
                if active_count >= MAX_CONCURRENT:
                    break

                job = pending.popleft()

                fits, node_name, _ = node_checker.can_fit(
                    int(job["plan_cpu"]),
                    int(round(job["plan_mem"] * 1024))
                )
                if not fits:
                    print("NODE CAPACITY DEFER:", job["job_id"])
                    pending.appendleft(job)
                    break

                attempts[job["job_id"]] += 1
                print("NODE FIT:", job["job_id"], "->", node_name)

                _, admitted = scheduler.schedule([job])

                if admitted:
                    retry_admitted += 1
                    print(
                        "RETRY ADMITTED:",
                        job["job_id"],
                        "attempt", attempts[job["job_id"]]
                    )
                    submit(job, node_name)
                elif attempts[job["job_id"]] < MAX_RETRIES:
                    pending.append(job)
                else:
                    retry_exhausted += 1
                    print("RETRY LIMIT:", job["job_id"])

                # Don't spin on jobs that still don't fit.
                if not admitted:
                    break

        if pending or running:
            time.sleep(POLL_SECONDS)

    print("\n===== KUBERNETES RETRY RESULTS =====")
    print("Submitted:", submitted)
    print("Completed:", completed)
    print("Failed:", failed)
    print("Retry admissions:", retry_admitted)
    print("Retry exhausted:", retry_exhausted)
    print("Pending:", len(pending))
    print("Waiting for node capacity:", len(node_waiting))
    reserved_ids = {
        r["job_id"] for r in initially_admitted
    } | {
        j["job_id"] for j in jobs
        if attempts[j["job_id"]] > 0
        and j["job_id"] not in {
            r["job_id"] for r in results
            if r["decision"] == "DEFER"
        }
    }
    print("Unreleased reservations:", len(reserved_ids - released))
    print("Tenant usage:", scheduler.tenant_usage)

    assert not pending
    assert not running
    assert all(
        usage["cpu"] == 0 and usage["mem"] == 0
        for usage in scheduler.tenant_usage.values()
    )
    print("KUBERNETES RETRY TEST: PASS")


if __name__ == "__main__":
    main()

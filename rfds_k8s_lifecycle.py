import time
import uuid

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rfds_integrated import RFDSScheduler

NAMESPACE = "rfds-validation"
MAX_CONCURRENT = 3
POLL_SECONDS = 1
JOB_TIMEOUT = 180


def make_job(job, batch_id):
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
                    containers=[container]
                )
            )
        )
    )


def terminal_status(batch, name):
    current = batch.read_namespaced_job(name, NAMESPACE)
    if current.status.succeeded:
        return "COMPLETE"
    if current.status.failed:
        return "FAILED"
    return None


def main():
    config.load_kube_config()
    batch = client.BatchV1Api()
    scheduler = RFDSScheduler()

    batch_id = uuid.uuid4().hex[:8]

    jobs = [{
        "job_id": f"rfds-life-{batch_id}-{i}",
        "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
        "task_type": 1,
        "instance_num": 1,
        "plan_cpu": 100,
        "plan_mem": 0.39,
        "deadline": 120,
        "simulate_failure": i == 5
    } for i in range(6)]

    results, admitted = scheduler.schedule(jobs)
    by_id = {j["job_id"]: j for j in jobs}

    queue = [by_id[r["job_id"]] for r in admitted]
    running = {}
    released = set()
    completed = 0
    failed = 0
    create_errors = 0

    def release_once(job):
        name = job["job_id"]
        if name not in released:
            scheduler.release_reservation(name)
            released.add(name)
            print("Reservation released:", name)

    print("Batch:", batch_id)
    print("Admission decisions:",
          {r["decision"]: sum(x["decision"] == r["decision"] for x in results)
           for r in results})

    try:
        while queue or running:
            # Check existing Kubernetes jobs.
            for name, job in list(running.items()):
                try:
                    state = terminal_status(batch, name)
                except ApiException as exc:
                    if exc.status == 404:
                        print("WARNING: Job disappeared; reservation retained:", name)
                        continue
                    raise

                if state:
                    print(name, state)
                    if state == "COMPLETE":
                        completed += 1
                    else:
                        failed += 1
                    release_once(job)
                    del running[name]

            # Submit work only while a slot is available.
            while queue and len(running) < MAX_CONCURRENT:
                job = queue.pop(0)
                name = job["job_id"]

                try:
                    batch.create_namespaced_job(
                        NAMESPACE, make_job(job, batch_id)
                    )
                    running[name] = job
                    print("SUBMITTED:", name)
                except ApiException as exc:
                    # Confirm that this run did not create the job.
                    try:
                        batch.read_namespaced_job(name, NAMESPACE)
                    except ApiException as check:
                        if check.status == 404:
                            release_once(job)
                            create_errors += 1
                            print("CREATE FAILED:", name, exc.reason)
                            continue
                    print("Job exists or state uncertain; reservation retained:", name)
                    raise

            if queue or running:
                time.sleep(POLL_SECONDS)

    except KeyboardInterrupt:
        print("Interrupt received: stopping only this batch's active jobs.")
        for name in list(running):
            try:
                batch.delete_namespaced_job(
                    name, NAMESPACE,
                    propagation_policy="Foreground"
                )
                print("Deletion requested:", name)
            except ApiException as exc:
                print("Deletion error:", name, exc.reason)

        # Wait for confirmed terminal state before releasing reservations.
        while running:
            for name, job in list(running.items()):
                try:
                    state = terminal_status(batch, name)
                except ApiException:
                    state = None

                if state:
                    print(name, state, "after interruption")
                    release_once(job)
                    del running[name]
            if running:
                time.sleep(POLL_SECONDS)

        # Queued jobs were never submitted, so they can be released.
        for job in queue:
            release_once(job)
        queue.clear()

    print("\n===== LIFECYCLE VALIDATION =====")
    print("Submitted:", len(admitted) - create_errors)
    print("Completed:", completed)
    print("Failed:", failed)
    print("Create errors:", create_errors)
    print("Unreleased reservations:", len(admitted) - len(released))
    print("Tenant usage:", scheduler.tenant_usage)


if __name__ == "__main__":
    main()

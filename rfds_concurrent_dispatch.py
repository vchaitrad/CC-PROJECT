import time
import uuid
import csv
from datetime import datetime, timezone
from pathlib import Path

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rfds_integrated import RFDSScheduler
from rfds_node_capacity import NodeCapacityChecker

NAMESPACE = "rfds-validation"
MAX_CONCURRENT = 3
POLL_SECONDS = 1
TIMEOUT_SECONDS = 210
SCHEDULING_LOG = Path("validation/node_start_delay.csv")


def make_jobs():
    return [{
        "job_id": f"rfds-batch-{i:02d}-{uuid.uuid4().hex[:6]}",
        "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
        "task_type": 1,
        "instance_num": 1,
        "plan_cpu": 100,
        "plan_mem": 0.39,
        "deadline": 120 + i * 10
    } for i in range(6)]


def make_k8s_job(job, selected_node=None):
    cpu = int(job["plan_cpu"])
    memory_mi = int(round(job["plan_mem"] * 1024))

    container = client.V1Container(
        name="work",
        image="python:3.11-slim",
        image_pull_policy="IfNotPresent",
        command=[
            "python", "-c",
            "import hashlib; x=b'x'; "
            "[(hashlib.sha256(x).digest()) for _ in range(10000)]"
        ],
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
            active_deadline_seconds=180,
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


def pod_phases(core, job_id):
    pods = core.list_namespaced_pod(
        namespace=NAMESPACE,
        label_selector=f"rfds-job-id={job_id}"
    ).items
    return [pod.status.phase for pod in pods if pod.status]


def job_state(batch, name):
    current = batch.read_namespaced_job(name, NAMESPACE)
    status = current.status

    if (status.succeeded or 0) > 0:
        return "COMPLETE"
    if (status.failed or 0) > 0:
        return "FAILED"
    return None


def main():
    config.load_kube_config()
    batch = client.BatchV1Api()
    core = client.CoreV1Api()

    scheduler = RFDSScheduler()
    node_checker = NodeCapacityChecker()
    pending = make_jobs()

    # Each entry stores the job and its own submission time.
    running = {}
    completed = set()
    failed = set()
    submitted = set()
    released = set()
    active_jobs = set()

    rejected = 0
    deferred = 0
    timed_out = 0

    def start_pod_accounting(name, job):
        if name not in active_jobs:
            scheduler.start_active_usage(
                job["tenant"], job["plan_cpu"], job["plan_mem"]
            )
            active_jobs.add(name)
            print("POD RUNNING; fairness accounting started:", name)

    def stop_pod_accounting(name, job):
        if name in active_jobs:
            scheduler.stop_active_usage(
                job["tenant"], job["plan_cpu"], job["plan_mem"]
            )
            active_jobs.remove(name)
            print("POD TERMINAL; fairness accounting stopped:", name)

    def release_once(name, job):
        if name not in released:
            scheduler.release_usage(
                job["tenant"], job["plan_cpu"], job["plan_mem"]
            )
            released.add(name)
            print("RESERVATION RELEASED:", name)

    def request_delete(name, entry):
        if entry["deletion_requested"]:
            return

        try:
            batch.delete_namespaced_job(
                name,
                NAMESPACE,
                propagation_policy="Foreground"
            )
            print("DELETION REQUESTED:", name)
        except ApiException as exc:
            if exc.status != 404:
                raise
            print("JOB ALREADY ABSENT; checking its Pods:", name)

        entry["deletion_requested"] = True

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
        phases = [
            pod.status.phase for pod in pods if pod.status
        ]
        any_running = "Running" in phases

        # Record actual Kubernetes scheduling delay once per job.
        if not entry.get("scheduling_recorded", False):
            for pod in pods:
                conditions = pod.status.conditions or []
                scheduled = next(
                    (
                        condition for condition in conditions
                        if condition.type == "PodScheduled"
                        and condition.status == "True"
                        and condition.last_transition_time is not None
                    ),
                    None
                )

                if scheduled is None or not pod.spec.node_name:
                    continue

                scheduled_at = scheduled.last_transition_time
                submitted_at = entry["submitted_at_utc"]
                delay = (
                    scheduled_at - submitted_at
                ).total_seconds()

                if delay < 0:
                    print("WARNING: invalid scheduling timestamp:", name)
                    continue

                SCHEDULING_LOG.parent.mkdir(
                    parents=True, exist_ok=True
                )
                write_header = not SCHEDULING_LOG.exists()

                with SCHEDULING_LOG.open(
                    "a", newline=""
                ) as logfile:
                    writer = csv.DictWriter(
                        logfile,
                        fieldnames=[
                            "job_id", "tenant", "node",
                            "submitted_at", "scheduled_at",
                            "start_delay_seconds"
                        ]
                    )
                    if write_header:
                        writer.writeheader()

                    writer.writerow({
                        "job_id": name,
                        "tenant": job["tenant"],
                        "node": pod.spec.node_name,
                        "submitted_at": submitted_at.isoformat(),
                        "scheduled_at": scheduled_at.isoformat(),
                        "start_delay_seconds": delay
                    })

                entry["scheduling_recorded"] = True
                print(
                    "SCHEDULING DELAY:",
                    name,
                    "| node:", pod.spec.node_name,
                    "| seconds:", round(delay, 3)
                )
                break
        all_pods_terminal = (
            not phases or all(p in ("Succeeded", "Failed") for p in phases)
        )

        if any_running:
            start_pod_accounting(name, job)

        terminal = state in ("COMPLETE", "FAILED")
        deletion_confirmed = (
            entry["deletion_requested"]
            and job_missing
            and not phases
        )

        if (terminal and all_pods_terminal) or deletion_confirmed:
            stop_pod_accounting(name, job)

            if state == "COMPLETE":
                completed.add(name)
                print(name, "COMPLETE")
            elif state == "FAILED":
                failed.add(name)
                print(name, "FAILED")
            else:
                failed.add(name)
                print(name, "DELETION CONFIRMED")

            release_once(name, job)
            return True

        if (
            not entry["deletion_requested"]
            and time.monotonic() - entry["submitted_at"] > TIMEOUT_SECONDS
        ):
            nonlocal timed_out
            timed_out += 1
            print(name, "TIMED OUT; requesting deletion")
            request_delete(name, entry)

        return False

    print("Starting RFDS concurrent dispatch")
    print("Workload:", len(pending), "jobs")
    print("Maximum concurrent jobs:", MAX_CONCURRENT)

    try:
        while pending or running:
            # Poll existing jobs before scheduling new ones.
            for name, entry in list(running.items()):
                if poll_one(name, entry):
                    del running[name]

            # Fill available execution slots.
            while pending and len(running) < MAX_CONCURRENT:
                pending.sort(key=lambda j: (
                    scheduler.fairness_share(j["tenant"]),
                    j["deadline"]
                ))

                job = pending[0]

                feasible = node_checker.feasible_nodes(
                    job["plan_cpu"],
                    int(round(job["plan_mem"] * 1024))
                )

                if not feasible:
                    deferred += 1
                    print(
                        job["job_id"],
                        "DEFER: no feasible node has sufficient capacity"
                    )
                    break

                selected = min(
                    feasible,
                    key=lambda node: (node["eq6_score"], node["node"])
                )
                job["selected_node"] = selected["node"]

                results, admitted = scheduler.schedule([job])
                result = results[0]

                if result["decision"] == "DEFER":
                    deferred += 1
                    print(job["job_id"], "DEFER:", result["reason"])
                    break

                pending.pop(0)

                if result["decision"] != "ADMIT":
                    rejected += 1
                    print(job["job_id"], "REJECT:", result["reason"])
                    continue

                name = job["job_id"]

                try:
                    created_job = batch.create_namespaced_job(
                        NAMESPACE, make_k8s_job(job, job['selected_node'])
                    )
                except ApiException as exc:
                    # Release only when the API confirms creation did not occur.
                    try:
                        batch.read_namespaced_job(name, NAMESPACE)
                    except ApiException as check:
                        if check.status == 404:
                            release_once(name, job)
                            print("CREATE FAILED:", name, exc.reason)
                            continue
                    raise RuntimeError(
                        f"Creation state uncertain; reservation retained: {name}"
                    ) from exc

                running[name] = {
                    "job": job,
                    "submitted_at": time.monotonic(),
                    "submitted_at_utc": created_job.metadata.creation_timestamp,
                    "scheduling_recorded": False,
                    "deletion_requested": False
                }
                submitted.add(name)

                print(
                    name, "SUBMITTED",
                    "| tenant:", job["tenant"],
                    "| risk:", result["risk"],
                    "| Eq6 node:", job["selected_node"],
                    "| Eq6 score:", round(selected["eq6_score"], 4)
                )

            if pending or running:
                time.sleep(POLL_SECONDS)

    except KeyboardInterrupt:
        print("Interrupted. Requesting deletion of this batch's jobs.")

        for name, entry in list(running.items()):
            request_delete(name, entry)

        # Do not release reservations until Jobs and their Pods are gone.
        while running:
            for name, entry in list(running.items()):
                if poll_one(name, entry):
                    del running[name]
            if running:
                time.sleep(POLL_SECONDS)

        # Pending jobs were never admitted and have no reservations.
        raise

    print("\n===== RFDS CONCURRENT RESULTS =====")
    print("Submitted:", len(submitted))
    print("Completed:", len(completed))
    print("Failed:", len(failed))
    print("Timed out:", timed_out)
    print("Rejected:", rejected)
    print("Deferred:", deferred)
    print("Still running:", len(running))
    print("Active fairness trackers:", len(active_jobs))
    print("Released reservations:", len(released))
    print("Tenant usage after completion:", scheduler.tenant_usage)
    print("Cumulative dominant-share-seconds:",
          scheduler.dominant_share_seconds)
    print("Weighted Jain fairness index:",
          round(scheduler.jain_fairness_index(), 4))


if __name__ == "__main__":
    main()

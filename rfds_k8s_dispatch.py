import time

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rfds_integrated import RFDSScheduler


NAMESPACE = "rfds-validation"
JOB_NAME = "rfds-live-001"


def main():
    config.load_kube_config()
    batch = client.BatchV1Api()

    scheduler = RFDSScheduler()

    job = {
        "job_id": JOB_NAME,
        "tenant": "tenant-a",
        "task_type": 1,
        "instance_num": 1,
        "plan_cpu": 100,
        "plan_mem": 0.39,
        "deadline": 120
    }

    results, admitted = scheduler.schedule([job])

    result = results[0]
    print("RFDS decision:", result["decision"])
    print("Risk:", result["risk"])
    print("Predictions:", {
        "P50": result["p50"],
        "P80": result["p80"],
        "P90": result["p90"]
    })

    if result["decision"] != "ADMIT":
        print("Job not submitted:", result["reason"])
        return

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
            requests={
                "cpu": f"{cpu}m",
                "memory": f"{memory_mi}Mi"
            },
            limits={
                "cpu": f"{cpu}m",
                "memory": f"{memory_mi}Mi"
            }
        )
    )

    pod_template = client.V1PodTemplateSpec(
        metadata=client.V1ObjectMeta(
            labels={"app": "rfds", "rfds-job": JOB_NAME}
        ),
        spec=client.V1PodSpec(
            restart_policy="Never",
            containers=[container]
        )
    )

    body = client.V1Job(
        metadata=client.V1ObjectMeta(
            name=JOB_NAME,
            namespace=NAMESPACE,
            labels={"managed-by": "rfds"}
        ),
        spec=client.V1JobSpec(
            backoff_limit=0,
            active_deadline_seconds=180,
            template=pod_template
        )
    )

    created = False
    terminal = False
    try:
        batch.create_namespaced_job(namespace=NAMESPACE, body=body)
        created = True
        print("Submitted:", JOB_NAME)
        print("Kubernetes requests:", f"{cpu}m CPU,", f"{memory_mi}Mi memory")

        start = time.time()
        while time.time() - start < 210:
            current = batch.read_namespaced_job(
                name=JOB_NAME, namespace=NAMESPACE
            )

            if current.status.succeeded:
                terminal = True
                print("Kubernetes result: COMPLETE")
                return

            if current.status.failed:
                terminal = True
                print("Kubernetes result: FAILED")
                print("Failure count:", current.status.failed)
                return

            time.sleep(2)

        print("Timed out waiting for Kubernetes completion.")

    except ApiException as exc:
        print("Kubernetes API error:", exc.status, exc.reason)
        raise

    finally:
        # Never release while the Job may still be running: that would let
        # a later decision overcommit the same capacity.
        if terminal or not created:
            scheduler.release_reservation(JOB_NAME)
            print("RFDS resource reservation released.")
        else:
            print("RFDS reservation retained: Job still active or unknown.")


if __name__ == "__main__":
    main()

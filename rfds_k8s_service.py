from kubernetes import client, config
from kubernetes.client.rest import ApiException

NAMESPACE = "rfds-validation"
JOB_TIMEOUT = 180


def get_batch_api():
    try:
        config.load_kube_config()
    except Exception:
        config.load_incluster_config()
    return client.BatchV1Api()


def make_job(job, selected_node=None):
    cpu = int(job["plan_cpu"])
    memory = int(round(job["plan_mem"] * 1024))
    name = job["job_id"]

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
            name=name,
            namespace=NAMESPACE,
            labels={"managed-by": "rfds"}
        ),
        spec=client.V1JobSpec(
            backoff_limit=0,
            active_deadline_seconds=JOB_TIMEOUT,
            template=client.V1PodTemplateSpec(
                metadata=client.V1ObjectMeta(
                    labels={"app": "rfds", "rfds-job": name}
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


def submit_job(job, selected_node=None):
    api = get_batch_api()
    return api.create_namespaced_job(
        namespace=NAMESPACE,
        body=make_job(job, selected_node)
    )


def get_job_status(name):
    api = get_batch_api()
    current = api.read_namespaced_job(name=name, namespace=NAMESPACE)
    status = current.status

    if (status.succeeded or 0) > 0:
        return "COMPLETED"
    if (status.failed or 0) > 0:
        return "FAILED"
    if (status.active or 0) > 0:
        return "RUNNING"
    return "PENDING"

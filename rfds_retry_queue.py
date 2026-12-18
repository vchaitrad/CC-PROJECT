from collections import deque
from rfds_integrated import RFDSScheduler

scheduler = RFDSScheduler(cpu_capacity=400, mem_capacity=1.0)

jobs = [{
    "job_id": f"queue-{i}",
    "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
    "task_type": 1,
    "instance_num": 1,
    "plan_cpu": 100,
    "plan_mem": 0.39,
    "deadline": 120
} for i in range(6)]

pending = deque(jobs)
active = {}
completed = []
max_retries = 10
attempts = {j["job_id"]: 0 for j in jobs}

while pending or active:
    # Fill available capacity.
    batch = list(pending)
    pending.clear()

    if batch:
        results, admitted = scheduler.schedule(batch)
        admitted_ids = {r["job_id"] for r in admitted}

        for job in batch:
            if job["job_id"] in admitted_ids:
                active[job["job_id"]] = job
            else:
                attempts[job["job_id"]] += 1
                if attempts[job["job_id"]] <= max_retries:
                    pending.append(job)
                else:
                    print("RETRY LIMIT:", job["job_id"])

    # Simulate one active job completing per cycle.
    if active:
        job_id = next(iter(active))
        job = active.pop(job_id)

        scheduler.release_reservation(job["job_id"])
        completed.append(job_id)
        print("COMPLETED:", job_id)

print("\n===== RETRY QUEUE RESULTS =====")
print("Total jobs:", len(jobs))
print("Completed:", len(completed))
print("Pending:", len(pending))
print("Tenant usage:", scheduler.tenant_usage)

assert len(completed) == len(jobs)
assert not pending
assert all(
    usage["cpu"] == 0 and usage["mem"] == 0
    for usage in scheduler.tenant_usage.values()
)
print("RETRY QUEUE TEST: PASS")

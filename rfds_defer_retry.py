from rfds_integrated import RFDSScheduler

scheduler = RFDSScheduler(cpu_capacity=400, mem_capacity=1.0)

jobs = [{
    "job_id": f"retry-{i}",
    "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
    "task_type": 1,
    "instance_num": 1,
    "plan_cpu": 100,
    "plan_mem": 0.39,
    "deadline": 120
} for i in range(6)]

results, admitted = scheduler.schedule(jobs)
deferred_ids = {
    r["job_id"] for r in results if r["decision"] == "DEFER"
}

print("Initial admitted:", len(admitted))
print("Initial deferred:", len(deferred_ids))

# Simulate completion of admitted jobs.
for job in admitted:
    original = next(j for j in jobs if j["job_id"] == job["job_id"])
    scheduler.release_reservation(original["job_id"])

retry_jobs = [j for j in jobs if j["job_id"] in deferred_ids]
retry_results, retry_admitted = scheduler.schedule(retry_jobs)

print("Retry admitted:", len(retry_admitted))
print("Retry decisions:", {
    r["job_id"]: r["decision"] for r in retry_results
})

for job in retry_admitted:
    original = next(j for j in retry_jobs if j["job_id"] == job["job_id"])
    scheduler.release_reservation(original["job_id"])

print("Final tenant usage:", scheduler.tenant_usage)

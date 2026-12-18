from collections import Counter
from rfds_integrated import RFDSScheduler

scheduler = RFDSScheduler(cpu_capacity=400, mem_capacity=1.0)

jobs = [{
    "job_id": f"capacity-{i}",
    "tenant": "tenant-A" if i % 2 == 0 else "tenant-B",
    "task_type": 1,
    "instance_num": 1,
    "plan_cpu": 100,
    "plan_mem": 0.39,
    "deadline": 120
} for i in range(6)]

results, admitted = scheduler.schedule(jobs)

print("===== CAPACITY PRESSURE TEST =====")
print("Decisions:", Counter(r["decision"] for r in results))
for r in results:
    print(r["job_id"], r["decision"], r["reason"])

print("Reserved usage:", scheduler.tenant_usage)

for r in admitted:
    job = next(j for j in jobs if j["job_id"] == r["job_id"])
    scheduler.release_reservation(job["job_id"])

print("Usage after release:", scheduler.tenant_usage)

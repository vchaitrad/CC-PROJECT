"""Reconstruction of the 102-job trace-replay comparison.

The original script that produced results/policy_comparison_trace_replay.csv
is not in the repository.  This is a NEW, documented reconstruction; it does
not claim to reproduce the historical numbers.  It uses the 102 genuinely
measured Kubernetes calibration runs in validation/kubernetes_cpu_extended.csv
as workload runtimes and resource requests.

Deadlines and tenant labels are DERIVED, not observed:
  tenant          = tenant-A for even row index, tenant-B for odd index
  runtime_estimate = learned P90 from AlibabaQuantilePredictor with
                     task_type=1, instance_num=1, plan_cpu=cpu_millicores,
                     plan_mem=0.125 GiB (the measured 128Mi request)
  deadline        = arrival + slack_factor * runtime_estimate
All four policies use the same Eq(6) node placement so that only ordering
differs.  Arrival is 0 for every job (batch replay).
"""

import argparse
import csv
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from models.alibaba_quantile_predictor import AlibabaQuantilePredictor

SOURCE = Path("validation/kubernetes_cpu_extended.csv")
OUTPUT = Path("results/trace_replay_reconstruction.csv")
SENSITIVITY = Path("results/trace_replay_sensitivity.csv")
ASSUMPTIONS = Path("results/trace_replay_assumptions.txt")
NODES = 4                      # control-plane + 3 workers in the kind cluster
NODE_CPU_M = 1000.0
NODE_MEM_MIB = 2048.0


def jain(values):
    values = list(values)
    if not values or sum(v * v for v in values) == 0:
        return 0.0
    return sum(values) ** 2 / (len(values) * sum(v * v for v in values))


def percentile(values, q):
    """Nearest-rank percentile, as used in the historical result file."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return float(ordered[index])


def cpu_utilization(jobs, makespan):
    if makespan <= 0:
        return 0.0
    work = sum(j["actual_seconds"] * j["cpu_m"] for j in jobs)
    return work / (makespan * NODES * NODE_CPU_M)


def load_workload(count, slack_factor, predictor=None):
    predictor = predictor or AlibabaQuantilePredictor()
    with SOURCE.open(newline="") as handle:
        rows = list(csv.DictReader(handle))[:count]

    jobs = []
    for index, row in enumerate(rows):
        cpu_m = float(row["cpu_millicores"])
        mem_mib = float(row["memory_mib"])
        predicted = predictor.predict(1, 1, cpu_m, 0.125)
        estimate = float(predicted["p90"])
        jobs.append({
            "job_id": row["job"],
            "index": index,
            "arrival": 0.0,
            "tenant": "tenant-A" if index % 2 == 0 else "tenant-B",
            "cpu_m": cpu_m,
            "mem_mib": mem_mib,
            "actual_seconds": float(row["container_seconds"]),
            "estimate": estimate,
            "p50": float(predicted["p50"]),
            "p90": estimate,
            "deadline": slack_factor * estimate,
        })
    return jobs


def policy_key(policy, job, service_seconds, lambda_fairness=1.0):
    if policy == "fcfs":
        return (job["arrival"], job["index"])
    if policy == "edf":
        return (job["deadline"], job["index"])
    if policy == "lst":
        return (job["deadline"] - job["estimate"], job["index"])
    if policy == "rfds":
        # Eq (5): P_i = rho_i + lambda * deficit_u, using the learned P90
        # risk proxy because this is the learned-quantile variant.
        slack = job["deadline"] - job["arrival"]
        rho = 1.0 if job["p90"] > slack else 0.0
        total = sum(service_seconds.values())
        target = 1.0 / len(service_seconds)
        actual = (
            service_seconds.get(job["tenant"], 0.0) / total
            if total > 0 else 0.0
        )
        deficit = max(-1.0, min(1.0, (target - actual) / target))
        return (-(rho + lambda_fairness * deficit), job["index"])
    raise ValueError(f"Unknown policy: {policy}")


def eq6_score(node, job):
    return (
        (node["cpu_free"] - job["cpu_m"]) / node["cpu_total"]
        - (node["mem_free"] - job["mem_mib"]) / node["mem_total"]
    )


def simulate(jobs, policy):
    """Event-driven, non-preemptive capacity simulation.

    Returns per-job completion records and aggregate metrics.  Capacity is
    never exceeded: a job starts only when a node has enough free CPU and
    memory, and its resources are held until it completes.
    """
    nodes = [{
        "name": f"node-{i}",
        "cpu_total": NODE_CPU_M,
        "mem_total": NODE_MEM_MIB,
        "cpu_free": NODE_CPU_M,
        "mem_free": NODE_MEM_MIB,
    } for i in range(NODES)]

    pending = list(jobs)
    running = []
    completed = []
    service_seconds = {"tenant-A": 0.0, "tenant-B": 0.0}
    now = 0.0

    while pending or running:
        for entry in list(running):
            if entry["finish"] <= now:
                job = entry["job"]
                node = entry["node"]
                node["cpu_free"] += job["cpu_m"]
                node["mem_free"] += job["mem_mib"]
                share = max(
                    job["cpu_m"] / node["cpu_total"],
                    job["mem_mib"] / node["mem_total"]
                )
                service_seconds[job["tenant"]] += share * job["actual_seconds"]
                completed.append({
                    **job,
                    "start": entry["start"],
                    "completion": now,
                    "met": now <= job["deadline"],
                    "node": node["name"],
                })
                running.remove(entry)

        pending.sort(key=lambda j: policy_key(policy, j, service_seconds))
        for job in list(pending):
            feasible = [
                n for n in nodes
                if n["cpu_free"] >= job["cpu_m"]
                and n["mem_free"] >= job["mem_mib"]
            ]
            if not feasible:
                continue
            node = min(feasible, key=lambda n: (eq6_score(n, job), n["name"]))
            node["cpu_free"] -= job["cpu_m"]
            node["mem_free"] -= job["mem_mib"]
            running.append({
                "job": job,
                "node": node,
                "start": now,
                "finish": now + job["actual_seconds"]
            })
            pending.remove(job)

        if running:
            now = min(entry["finish"] for entry in running)
        elif pending:
            # Cannot happen with identical arrivals and finite requests, but
            # guard against an infinite loop from malformed workloads.
            raise RuntimeError("No running jobs and no feasible node")

    times = [j["completion"] for j in completed]
    misses = sum(not j["met"] for j in completed)
    by_tenant = {}
    for tenant in service_seconds:
        tenant_jobs = [j for j in completed if j["tenant"] == tenant]
        by_tenant[tenant] = (
            sum(j["met"] for j in tenant_jobs) / len(tenant_jobs)
            if tenant_jobs else 0.0
        )
    makespan = max(times) if times else 0.0
    return completed, {
        "jobs": len(completed),
        "deadline_misses": misses,
        "deadline_miss_ratio": misses / len(completed) if completed else 0.0,
        "avg_completion_seconds": sum(times) / len(times) if times else 0.0,
        "p90_completion_seconds": percentile(times, 0.9),
        "makespan_seconds": makespan,
        "cpu_utilization": cpu_utilization(completed, makespan),
        "tenant_jain_fairness": jain(by_tenant.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=102)
    parser.add_argument("--slack-factor", type=float, default=2.0)
    parser.add_argument(
        "--sensitivity", action="store_true",
        help="replay several deadline slack factors and write a CSV"
    )
    args = parser.parse_args()

    if args.sensitivity:
        rows = []
        for factor in (1.2, 1.5, 2.0, 3.0):
            factor_jobs = load_workload(args.jobs, factor)
            for policy in ("fcfs", "edf", "lst", "rfds"):
                _, metrics = simulate(factor_jobs, policy)
                rows.append({
                    "slack_factor": factor,
                    "policy": policy,
                    **metrics
                })
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        with SENSITIVITY.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        for row in rows:
            print(
                f'slack={row["slack_factor"]} {row["policy"]:5} '
                f'misses={row["deadline_misses"]:>3} '
                f'avg={row["avg_completion_seconds"]:.2f}s'
            )
        print(f"Saved: {SENSITIVITY}")
        return

    jobs = load_workload(args.jobs, args.slack_factor)
    rows = []
    for policy in ("fcfs", "edf", "lst", "rfds"):
        _, metrics = simulate(jobs, policy)
        rows.append({"policy": policy, **metrics})

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    assumptions = "\n".join([
        "Trace-replay reconstruction (new script, not the historical one)",
        f"workload source: {SOURCE} ({len(jobs)} measured jobs)",
        f"slack factor for derived deadlines: {args.slack_factor}",
        f"nodes: {NODES} x {NODE_CPU_M:.0f}m CPU / {NODE_MEM_MIB:.0f}Mi",
        "tenant labels: derived from row parity (synthetic)",
        "runtime estimates: learned P90 from AlibabaQuantilePredictor",
        "placement: Eq(6) minimum residual for all policies (ordering only differs)",
        "arrivals: all zero (batch replay); non-preemptive; no retries",
        "This is one deterministic run; it is not a statistical comparison.",
    ]) + "\n"
    ASSUMPTIONS.parent.mkdir(parents=True, exist_ok=True)
    ASSUMPTIONS.write_text(assumptions)

    print(assumptions)
    for row in rows:
        print(
            f'{row["policy"]:5} misses={row["deadline_misses"]:>3} '
            f'ratio={row["deadline_miss_ratio"]:.3f} '
            f'avg={row["avg_completion_seconds"]:.2f}s '
            f'makespan={row["makespan_seconds"]:.1f}s '
            f'Jain={row["tenant_jain_fairness"]:.3f}'
        )
    print(f"Saved: {OUTPUT}")


if __name__ == "__main__":
    main()

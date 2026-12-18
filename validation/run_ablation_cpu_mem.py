"""CPU-only vs CPU-plus-memory ablation experiment (Task 3).

Runs the RFDS concurrent dispatcher twice with identical workloads and
seeds, once with CPU-only Eq.(6) placement (--cpu-only) and once with the
default CPU-plus-memory Eq.(6) placement.  Saves results to separate files
and prints a comparison.  Does not modify or overwrite existing results.

Usage:
    .venv/bin/python validation/run_ablation_cpu_mem.py \
        --jobs 6 --seed 21 --work-units 1000000 --deadline-base 120
"""

import argparse
import csv
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISPATCHER = ROOT / "rfds_concurrent_dispatch.py"
PY = sys.executable

OUTPUT_CPU_ONLY = ROOT / "results" / "ablation_cpu_only.csv"
OUTPUT_CPU_MEM = ROOT / "results" / "ablation_cpu_memory.csv"
COMPARISON = ROOT / "results" / "ablation_cpu_mem_comparison.csv"


def run_dispatcher(jobs, seed, work_units, deadline_base, cpu_only,
                   max_concurrent=3):
    """Run the dispatcher once and return the run_id and telemetry rows."""
    run_id = (
        f"ablation-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        f"-{__import__('uuid').uuid4().hex[:4]}"
    )
    # We don't pass run_id to the dispatcher; it generates its own.
    # Instead we capture it from the output or from the telemetry file.
    cmd = [
        str(PY), str(DISPATCHER),
        "--jobs", str(jobs),
        "--seed", str(seed),
        "--work-units", str(work_units),
        "--deadline-base", str(deadline_base),
        "--max-concurrent", str(max_concurrent),
    ]
    if cpu_only:
        cmd.append("--cpu-only")

    print(f"  Running dispatcher: {' '.join(cmd[3:])} "
          f"{'(cpu-only)' if cpu_only else '(cpu+memory)'}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    print(result.stdout)
    if result.returncode != 0:
        print("STDERR:", result.stderr[-2000:])
        raise RuntimeError(f"Dispatcher failed with exit {result.returncode}")

    return run_id


def load_telemetry_rows(path):
    """Load all rows from a telemetry CSV."""
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def filter_rows_by_mode(rows, mode):
    """Filter telemetry rows by ablation_mode."""
    return [r for r in rows if r.get("ablation_mode") == mode]


def aggregate(rows, mode_label):
    """Aggregate telemetry rows into summary metrics."""
    if not rows:
        return {
            "mode": mode_label,
            "jobs": 0, "submitted": 0, "completed": 0, "failed": 0,
            "deferred": 0, "rejected": 0, "deadlines_met": 0,
            "dsr": 0.0, "jain": 0.0,
            "mean_execution_seconds": 0.0,
        }
    submitted = len(rows)
    completed = sum(1 for r in rows if r["result"] == "COMPLETE")
    failed = sum(1 for r in rows if r["result"] == "FAILED")
    met = sum(1 for r in rows if r["deadline_met"] == "True")
    dsr = met / submitted if submitted else 0.0
    exec_times = [
        float(r["execution_seconds"])
        for r in rows
        if r["execution_seconds"] not in ("", None)
    ]
    mean_exec = sum(exec_times) / len(exec_times) if exec_times else 0.0

    # Jain over per-tenant DSR
    tenant_met = {}
    tenant_total = {}
    for r in rows:
        t = r["tenant"]
        tenant_total[t] = tenant_total.get(t, 0) + 1
        if r["deadline_met"] == "True":
            tenant_met[t] = tenant_met.get(t, 0) + 1
    rates = []
    for t in tenant_total:
        rates.append(tenant_met.get(t, 0) / tenant_total[t])
    jain = (sum(rates) ** 2) / (len(rates) * sum(r * r for r in rates)) \
        if rates else 0.0

    return {
        "mode": mode_label,
        "jobs": len(rows),
        "submitted": submitted,
        "completed": completed,
        "failed": failed,
        "deferred": sum(1 for r in rows if r["decision"] == "DEFER"),
        "rejected": sum(1 for r in rows if r["decision"] == "REJECT"),
        "deadlines_met": met,
        "dsr": round(dsr, 4),
        "jain": round(jain, 4),
        "mean_execution_seconds": round(mean_exec, 4),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--seed", type=int, default=21)
    parser.add_argument("--work-units", type=int, default=1_000_000)
    parser.add_argument("--deadline-base", type=int, default=120)
    parser.add_argument("--max-concurrent", type=int, default=3)
    args = parser.parse_args()

    # Run CPU-only ablation
    print(f"=== Task 3: CPU-only vs CPU+memory ablation ===")
    print(f"Workload: {args.jobs} jobs, seed {args.seed}, "
          f"{args.work_units} work units, deadline base {args.deadline_base}s")
    print()

    run_cpu_only = run_dispatcher(
        args.jobs, args.seed, args.work_units, args.deadline_base,
        cpu_only=True, max_concurrent=args.max_concurrent
    )
    run_cpu_mem = run_dispatcher(
        args.jobs, args.seed, args.work_units, args.deadline_base,
        cpu_only=False, max_concurrent=args.max_concurrent
    )

    # Load telemetry and filter by ablation mode
    all_rows = load_telemetry_rows(ROOT / "results" / "k8s_job_telemetry.csv")
    cpu_only_rows = filter_rows_by_mode(all_rows, "cpu_only")
    cpu_mem_rows = filter_rows_by_mode(all_rows, "default")

    # The "default" mode includes all previous non-ablation runs too,
    # so we need to filter by the specific run. But since we just ran
    # the default dispatcher, the most recent "default" rows are ours.
    # For a clean comparison, take the last N rows of each mode where
    # N = args.jobs.
    cpu_only_rows = cpu_only_rows[-args.jobs:] if cpu_only_rows else []
    cpu_mem_rows = cpu_mem_rows[-args.jobs:] if cpu_mem_rows else []

    summary_cpu_only = aggregate(cpu_only_rows, "cpu_only")
    summary_cpu_mem = aggregate(cpu_mem_rows, "cpu+memory")

    # Write individual result files
    OUTPUT_CPU_ONLY.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_CPU_ONLY.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_cpu_only.keys()))
        writer.writeheader()
        writer.writerow(summary_cpu_only)

    with OUTPUT_CPU_MEM.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_cpu_mem.keys()))
        writer.writeheader()
        writer.writerow(summary_cpu_mem)

    # Write comparison file
    comparison = {
        "comparison": "cpu_only_vs_cpu_memory",
        "seed": args.seed,
        "jobs": args.jobs,
        "work_units": args.work_units,
        "deadline_base": args.deadline_base,
        "cpu_only_dsr": summary_cpu_only["dsr"],
        "cpu_mem_dsr": summary_cpu_mem["dsr"],
        "cpu_only_jain": summary_cpu_only["jain"],
        "cpu_mem_jain": summary_cpu_mem["jain"],
        "cpu_only_misses": summary_cpu_only["jobs"] - summary_cpu_only["deadlines_met"],
        "cpu_mem_misses": summary_cpu_mem["jobs"] - summary_cpu_mem["deadlines_met"],
        "cpu_only_mean_exec": summary_cpu_only["mean_execution_seconds"],
        "cpu_mem_mean_exec": summary_cpu_mem["mean_execution_seconds"],
        "cpu_only_deferred": summary_cpu_only["deferred"],
        "cpu_mem_deferred": summary_cpu_mem["deferred"],
        "cpu_only_rejected": summary_cpu_only["rejected"],
        "cpu_mem_rejected": summary_cpu_mem["rejected"],
    }

    COMPARISON.parent.mkdir(parents=True, exist_ok=True)
    write_header = not COMPARISON.exists()
    with COMPARISON.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(comparison.keys()))
        if write_header:
            writer.writeheader()
        writer.writerow(comparison)

    # Print results
    print()
    print("=== CPU-only vs CPU+memory ablation results ===")
    print(f"{'Metric':<30} {'CPU-only':<12} {'CPU+Memory':<12}")
    print(f"{'='*30} {'='*12} {'='*12}")
    print(f"{'Deadlines met':<30} "
          f"{summary_cpu_only['deadlines_met']}/{summary_cpu_only['jobs']:<12} "
          f"{summary_cpu_mem['deadlines_met']}/{summary_cpu_mem['jobs']:<12}")
    print(f"{'DSR':<30} {summary_cpu_only['dsr']:<12} {summary_cpu_mem['dsr']:<12}")
    print(f"{'Jain fairness':<30} {summary_cpu_only['jain']:<12} {summary_cpu_mem['jain']:<12}")
    print(f"{'Deadline misses':<30} {summary_cpu_only['jobs'] - summary_cpu_only['deadlines_met']:<12} {summary_cpu_mem['jobs'] - summary_cpu_mem['deadlines_met']:<12}")
    print(f"{'Mean execution (s)':<30} {summary_cpu_only['mean_execution_seconds']:<12} {summary_cpu_mem['mean_execution_seconds']:<12}")
    print(f"{'Deferred':<30} {summary_cpu_only['deferred']:<12} {summary_cpu_mem['deferred']:<12}")
    print(f"{'Rejected':<30} {summary_cpu_only['rejected']:<12} {summary_cpu_mem['rejected']:<12}")
    print()
    print(f"Saved: {OUTPUT_CPU_ONLY}")
    print(f"Saved: {OUTPUT_CPU_MEM}")
    print(f"Saved: {COMPARISON}")


if __name__ == "__main__":
    main()

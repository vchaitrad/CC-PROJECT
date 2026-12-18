"""Admission-control ablation experiment (Task 4).

Runs the RFDS concurrent dispatcher three times with identical workloads
and seeds:
  1. Default RFDS (normal admission, no marginal-risk threshold)
  2. Marginal-risk admission (--marginal-risk-threshold 0.1)
  3. No-admission ablation (--no-admission)

Saves results to separate files and prints a comparison.  Does not modify
or overwrite existing results.

Usage:
    .venv/bin/python validation/run_ablation_admission.py \
        --jobs 6 --seed 21 --work-units 1000000 --deadline-base 120
"""

import argparse
import csv
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISPATCHER = ROOT / "rfds_concurrent_dispatch.py"
PY = sys.executable

OUTPUT_DEFAULT = ROOT / "results" / "ablation_admission_default.csv"
OUTPUT_MARGINAL = ROOT / "results" / "ablation_admission_marginal.csv"
OUTPUT_NO_ADMISSION = ROOT / "results" / "ablation_admission_no_admission.csv"
COMPARISON = ROOT / "results" / "ablation_admission_comparison.csv"


def run_dispatcher(jobs, seed, work_units, deadline_base, marginal_threshold,
                   no_admission, max_concurrent=3):
    """Run the dispatcher once with the given admission configuration."""
    cmd = [
        str(PY), str(DISPATCHER),
        "--jobs", str(jobs),
        "--seed", str(seed),
        "--work-units", str(work_units),
        "--deadline-base", str(deadline_base),
        "--max-concurrent", str(max_concurrent),
    ]
    if marginal_threshold is not None:
        cmd += ["--marginal-risk-threshold", str(marginal_threshold)]
    if no_admission:
        cmd.append("--no-admission")

    mode_label = "no_admission" if no_admission else (
        f"marginal_risk_{marginal_threshold}" if marginal_threshold is not None
        else "default"
    )
    print(f"  Running dispatcher: {' '.join(cmd[3:])} ({mode_label})")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    print(result.stdout)
    if result.returncode != 0:
        print("STDERR:", result.stderr[-2000:])
        raise RuntimeError(f"Dispatcher failed with exit {result.returncode}")

    return mode_label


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
            "deferred": 0, "rejected": 0, "admitted": 0,
            "deadlines_met": 0, "dsr": 0.0, "jain": 0.0,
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

    admitted = sum(1 for r in rows if r["decision"] == "ADMIT")
    deferred = sum(1 for r in rows if r["decision"] == "DEFER")
    rejected = sum(1 for r in rows if r["decision"] == "REJECT")

    return {
        "mode": mode_label,
        "jobs": len(rows),
        "submitted": submitted,
        "completed": completed,
        "failed": failed,
        "admitted": admitted,
        "deferred": deferred,
        "rejected": rejected,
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
    parser.add_argument(
        "--marginal-threshold", type=float, default=0.1,
        help="Marginal-risk threshold for the risk-aware variant"
    )
    args = parser.parse_args()

    print(f"=== Task 4: Admission-control ablation ===")
    print(f"Workload: {args.jobs} jobs, seed {args.seed}, "
          f"{args.work_units} work units, deadline base {args.deadline_base}s")
    print()

    # Run three variants with identical workloads and seeds
    run_default = run_dispatcher(
        args.jobs, args.seed, args.work_units, args.deadline_base,
        marginal_threshold=None, no_admission=False,
        max_concurrent=args.max_concurrent
    )
    run_marginal = run_dispatcher(
        args.jobs, args.seed, args.work_units, args.deadline_base,
        marginal_threshold=args.marginal_threshold, no_admission=False,
        max_concurrent=args.max_concurrent
    )
    run_no_admission = run_dispatcher(
        args.jobs, args.seed, args.work_units, args.deadline_base,
        marginal_threshold=None, no_admission=True,
        max_concurrent=args.max_concurrent
    )

    # Load telemetry and filter by ablation mode
    all_rows = load_telemetry_rows(ROOT / "results" / "k8s_job_telemetry.csv")
    default_rows = filter_rows_by_mode(all_rows, "default")
    marginal_rows = filter_rows_by_mode(all_rows, "marginal_risk")
    no_admission_rows = filter_rows_by_mode(all_rows, "no_admission")

    # Take only the most recent N rows of each mode (N = args.jobs)
    # since previous runs of the same mode may exist.
    default_rows = default_rows[-args.jobs:] if default_rows else []
    marginal_rows = marginal_rows[-args.jobs:] if marginal_rows else []
    no_admission_rows = no_admission_rows[-args.jobs:] if no_admission_rows else []

    summary_default = aggregate(default_rows, "default")
    summary_marginal = aggregate(marginal_rows, "marginal_risk")
    summary_no_admission = aggregate(no_admission_rows, "no_admission")

    # Write individual result files
    for path, summary in [
        (OUTPUT_DEFAULT, summary_default),
        (OUTPUT_MARGINAL, summary_marginal),
        (OUTPUT_NO_ADMISSION, summary_no_admission),
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(summary.keys()))
            writer.writeheader()
            writer.writerow(summary)

    # Write comparison file
    comparison = {
        "comparison": "admission_control_ablation",
        "seed": args.seed,
        "jobs": args.jobs,
        "work_units": args.work_units,
        "deadline_base": args.deadline_base,
        "marginal_threshold": args.marginal_threshold,
        "default_dsr": summary_default["dsr"],
        "marginal_dsr": summary_marginal["dsr"],
        "no_admission_dsr": summary_no_admission["dsr"],
        "default_jain": summary_default["jain"],
        "marginal_jain": summary_marginal["jain"],
        "no_admission_jain": summary_no_admission["jain"],
        "default_admitted": summary_default["admitted"],
        "marginal_admitted": summary_marginal["admitted"],
        "no_admission_admitted": summary_no_admission["admitted"],
        "default_deferred": summary_default["deferred"],
        "marginal_deferred": summary_marginal["deferred"],
        "no_admission_deferred": summary_no_admission["deferred"],
        "default_rejected": summary_default["rejected"],
        "marginal_rejected": summary_marginal["rejected"],
        "no_admission_rejected": summary_no_admission["rejected"],
        "default_mean_exec": summary_default["mean_execution_seconds"],
        "marginal_mean_exec": summary_marginal["mean_execution_seconds"],
        "no_admission_mean_exec": summary_no_admission["mean_execution_seconds"],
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
    print("=== Admission-control ablation results ===")
    print(f"{'Metric':<30} {'Default':<14} {'Marginal-risk':<14} {'No-admission':<14}")
    print(f"{'='*30} {'='*14} {'='*14} {'='*14}")
    print(f"{'Admitted':<30} "
          f"{summary_default['admitted']}/{summary_default['jobs']:<14} "
          f"{summary_marginal['admitted']}/{summary_marginal['jobs']:<14} "
          f"{summary_no_admission['admitted']}/{summary_no_admission['jobs']:<14}")
    print(f"{'Deferred':<30} {summary_default['deferred']:<14} "
          f"{summary_marginal['deferred']:<14} {summary_no_admission['deferred']:<14}")
    print(f"{'Rejected':<30} {summary_default['rejected']:<14} "
          f"{summary_marginal['rejected']:<14} {summary_no_admission['rejected']:<14}")
    print(f"{'Deadlines met':<30} "
          f"{summary_default['deadlines_met']}/{summary_default['jobs']:<14} "
          f"{summary_marginal['deadlines_met']}/{summary_marginal['jobs']:<14} "
          f"{summary_no_admission['deadlines_met']}/{summary_no_admission['jobs']:<14}")
    print(f"{'DSR':<30} {summary_default['dsr']:<14} {summary_marginal['dsr']:<14} {summary_no_admission['dsr']:<14}")
    print(f"{'Jain fairness':<30} {summary_default['jain']:<14} {summary_marginal['jain']:<14} {summary_no_admission['jain']:<14}")
    print(f"{'Mean execution (s)':<30} {summary_default['mean_execution_seconds']:<14} {summary_marginal['mean_execution_seconds']:<14} {summary_no_admission['mean_execution_seconds']:<14}")
    print()
    print(f"Saved: {OUTPUT_DEFAULT}")
    print(f"Saved: {OUTPUT_MARGINAL}")
    print(f"Saved: {OUTPUT_NO_ADMISSION}")
    print(f"Saved: {COMPARISON}")
    print()
    print("NOTE: The no-admission variant admits every job with a feasible "
          "node, bypassing REJECT/DEFER from admission control. This may "
          "increase submitted count but does not change Kubernetes capacity "
          "limits — jobs still need a feasible node.")


if __name__ == "__main__":
    main()

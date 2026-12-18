"""Task 5 — Statistical evaluation across 10+ seeds (simulation-based).

This script extends the Part A dispatcher experiment framework to 10+ seeds
using an in-memory simulation.  It replicates the EXACT workload generation
and policy-selection logic from rfds.py / ablation.py / risk.py, but instead
of submitting real Kubernetes Jobs it advances simulated time and tracks
completion.  Results are clearly labeled as simulation and are saved to
SEPARATE files from the original five-seed results.

Workload generation (identical to rfds.py):
  * 12 jobs per seed
  * est = rng.choice([20, 30, 40])
  * actual = round(est * uniform(0.6, 1.6))
  * due = arrival + round(est * uniform(1.2, 2.5))
  * arrival += rng.randint(3, 9)
  * tenant = rng.choice("ab")
  * Max 3 concurrent jobs

Policies:
  * fcfs  — arrival time
  * edf   — earliest deadline
  * lst   — least slack = due - est
  * rfds  — (can_still_finish, tenant_service_used, due)
  * nofair — (can_still_finish, due)  [ablation: no fairness term]
  * nofeas — (tenant_service_used, due)  [ablation: no feasibility term]
  * risk   — (est * q > due, tenant_service_used, due)  [pessimistic runtime]

Outputs:
  * results/statistical_tests_10seeds.csv  — per-seed per-policy metrics
  * results/statistical_tests_10seeds_summary.txt  — DSR, Jain, CIs, tests

This is a SIMULATION of the RFDS scheduling logic.  It does not submit
Kubernetes Jobs and does not measure real cluster timing.  The original
five-seed real-K8s results in results/statistical_tests.csv are preserved
unchanged.
"""

import argparse
import csv
import json
import math
import random
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy.stats import binomtest, wilcoxon

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "results"

POLICIES = ["fcfs", "edf", "lst", "rfds", "nofair", "nofeas", "risk"]
MAX_CONCURRENT = 3


def generate_jobs(seed, n_jobs=12):
    """Replicate rfds.py workload generation exactly."""
    rng = random.Random(seed)
    jobs = []
    arrival = 0
    for i in range(n_jobs):
        est = rng.choice([20, 30, 40])
        jobs.append({
            "name": f"j{i:02}",
            "tenant": rng.choice("ab"),
            "arrival": arrival,
            "est": est,
            "actual": round(est * rng.uniform(0.6, 1.6)),
            "due": arrival + round(est * rng.uniform(1.2, 2.5)),
        })
        arrival += rng.randint(3, 9)
    return jobs


def policy_key(policy):
    """Return the sort key function for a policy, replicating rfds.py
    and ablation.py / risk.py exactly."""
    if policy == "fcfs":
        return lambda j, now, used: j["arrival"]
    if policy == "edf":
        return lambda j, now, used: j["due"]
    if policy == "lst":
        return lambda j, now, used: j["due"] - j["est"]
    if policy == "rfds":
        return lambda j, now, used: (
            now + j["est"] > j["due"], used[j["tenant"]], j["due"]
        )
    if policy == "nofair":
        return lambda j, now, used: (
            now + j["est"] > j["due"], j["due"]
        )
    if policy == "nofeas":
        return lambda j, now, used: (
            used[j["tenant"]], j["due"]
        )
    if policy == "risk":
        # risk.py uses a fixed pessimistic quantile q drawn once per run
        # with random.Random(999), 200 samples, 160th percentile.
        h = random.Random(999)
        q = sorted(h.uniform(0.6, 1.6) for _ in range(200))[159]
        return lambda j, now, used: (
            now + j["est"] * q > j["due"], used[j["tenant"]], j["due"]
        )
    raise ValueError(f"Unknown policy: {policy}")


def simulate(jobs, policy, q=None):
    """Event-driven simulation of the dispatcher.

    Replicates the loop in rfds.py:
      * Jobs arrive at their arrival time and enter the queue.
      * While a slot is free and jobs are queued, select the highest
        priority job and "submit" it (it runs for `actual` seconds).
      * When a job completes, check if completion time <= due.
    """
    key = policy_key(policy)

    now = 0.0
    pending = list(jobs)  # not yet arrived
    queue = []
    running = {}  # name -> (job, finish_time)
    met = 0
    used = defaultdict(float)  # tenant -> sum of est for admitted jobs

    # Pre-compute pessimistic quantile for risk policy once
    if policy == "risk" and q is None:
        h = random.Random(999)
        q = sorted(h.uniform(0.6, 1.6) for _ in range(200))[159]

    job_records = []

    while pending or queue or running:
        # Advance time: either to next arrival or next completion
        next_arrival = min((j["arrival"] for j in pending), default=None)
        next_finish = min((ft for _, ft in running.values()), default=None)

        candidates = [t for t in (next_arrival, next_finish) if t is not None]
        if not candidates:
            break
        now = min(candidates)

        # Arrivals at this time
        newly_arrived = [j for j in pending if j["arrival"] <= now]
        for j in newly_arrived:
            pending.remove(j)
            queue.append(j)

        # Completions at this time
        completed = [
            name for name, (j, ft) in running.items() if ft <= now + 1e-9
        ]
        for name in completed:
            j, _ = running.pop(name)
            ok = now <= j["due"]
            if ok:
                met += 1
            job_records.append({
                "job_id": j["name"],
                "tenant": j["tenant"],
                "est": j["est"],
                "actual": j["actual"],
                "due": j["due"],
                "completion": now,
                "met": ok,
                "policy": policy,
            })

        # Submit queued jobs while slots are free
        while queue and len(running) < MAX_CONCURRENT:
            j = min(queue, key=lambda jj: key(jj, now, used))
            queue.remove(j)
            used[j["tenant"]] += j["est"]
            finish = now + j["actual"]
            running[j["name"]] = (j, finish)

    return job_records, met


def jain(values):
    values = list(values)
    if not values or sum(v * v for v in values) == 0:
        return 0.0
    return sum(values) ** 2 / (len(values) * sum(v * v for v in values))


def percentile(values, q):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return float(ordered[index])


def holm(pvalues):
    ordered = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    adjusted = [0.0] * len(pvalues)
    running = 0.0
    for rank, index in enumerate(ordered):
        value = (len(pvalues) - rank) * pvalues[index]
        running = max(running, min(1.0, value))
        adjusted[index] = running
    return adjusted


def bootstrap_ci(values, n_bootstrap=10000, alpha=0.05, seed=42):
    """Percentile bootstrap confidence interval for the mean."""
    rng = np.random.default_rng(seed)
    values = np.asarray(values, dtype=float)
    n = len(values)
    if n == 0:
        return (0.0, 0.0)
    boots = rng.choice(values, size=(n_bootstrap, n), replace=True)
    means = boots.mean(axis=1)
    lo = np.percentile(means, 100 * alpha / 2)
    hi = np.percentile(means, 100 * (1 - alpha / 2))
    return (float(lo), float(hi))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+",
                        default=list(range(1, 11)),
                        help="Random seeds (default: 1..10)")
    parser.add_argument("--jobs", type=int, default=12,
                        help="Jobs per seed (default: 12)")
    parser.add_argument("--n-bootstrap", type=int, default=10000,
                        help="Bootstrap resamples for CIs")
    args = parser.parse_args()

    print(f"=== Task 5: Statistical evaluation across {len(args.seeds)} seeds ===")
    print(f"Policies: {', '.join(POLICIES)}")
    print(f"Jobs per seed: {args.jobs}")
    print(f"Seeds: {args.seeds}")
    print(f"Mode: SIMULATION (no Kubernetes Jobs submitted)")
    print()

    # Run simulation for every policy × seed
    all_records = []
    per_seed_policy = {}  # (policy, seed) -> list of job records

    for policy in POLICIES:
        for seed in args.seeds:
            jobs = generate_jobs(seed, n_jobs=args.jobs)
            records, met = simulate(jobs, policy)
            per_seed_policy[(policy, seed)] = records
            all_records.extend(records)

    # Aggregate per-seed per-policy metrics
    summary_rows = []
    for policy in POLICIES:
        for seed in args.seeds:
            records = per_seed_policy[(policy, seed)]
            met = sum(1 for r in records if r["met"])
            total = len(records)
            dsr = met / total if total else 0.0
            misses = total - met
            completions = [r["completion"] for r in records]
            mean_completion = sum(completions) / len(completions) if completions else 0.0

            # Per-tenant DSR for Jain
            tenant_met = defaultdict(int)
            tenant_total = defaultdict(int)
            for r in records:
                tenant_total[r["tenant"]] += 1
                if r["met"]:
                    tenant_met[r["tenant"]] += 1
            rates = [tenant_met[t] / tenant_total[t] for t in tenant_total]
            j = jain(rates)

            summary_rows.append({
                "policy": policy,
                "seed": seed,
                "jobs": total,
                "met": met,
                "misses": misses,
                "dsr": round(dsr, 4),
                "jain": round(j, 4),
                "mean_completion_seconds": round(mean_completion, 4),
            })

    # Aggregate across seeds per policy
    policy_summary = []
    for policy in POLICIES:
        policy_rows = [r for r in summary_rows if r["policy"] == policy]
        dsrs = [r["dsr"] for r in policy_rows]
        jains = [r["jain"] for r in policy_rows]
        completions = [r["mean_completion_seconds"] for r in policy_rows]
        total_met = sum(r["met"] for r in policy_rows)
        total_jobs = sum(r["jobs"] for r in policy_rows)
        total_misses = sum(r["misses"] for r in policy_rows)

        ci_dsr = bootstrap_ci(dsrs, n_bootstrap=args.n_bootstrap)
        ci_jain = bootstrap_ci(jains, n_bootstrap=args.n_bootstrap)
        ci_completion = bootstrap_ci(completions, n_bootstrap=args.n_bootstrap)

        policy_summary.append({
            "policy": policy,
            "seeds": len(policy_rows),
            "jobs": total_jobs,
            "met": total_met,
            "misses": total_misses,
            "mean_dsr": round(total_met / total_jobs, 4) if total_jobs else 0.0,
            "dsr_ci_lo": round(ci_dsr[0], 4),
            "dsr_ci_hi": round(ci_dsr[1], 4),
            "mean_jain": round(sum(jains) / len(jains), 4) if jains else 0.0,
            "jain_ci_lo": round(ci_jain[0], 4),
            "jain_ci_hi": round(ci_jain[1], 4),
            "mean_completion_seconds": round(sum(completions) / len(completions), 4) if completions else 0.0,
            "completion_ci_lo": round(ci_completion[0], 4),
            "completion_ci_hi": round(ci_completion[1], 4),
        })

    # Statistical tests: RFDS vs each baseline
    rfds_dsrs = {
        s: next(r["dsr"] for r in summary_rows
                if r["policy"] == "rfds" and r["seed"] == s)
        for s in args.seeds
    }

    test_rows = []
    pvalues = []
    for baseline in POLICIES:
        if baseline == "rfds":
            continue
        baseline_dsrs = {
            s: next(r["dsr"] for r in summary_rows
                    if r["policy"] == baseline and r["seed"] == s)
            for s in args.seeds
        }
        common_seeds = sorted(set(rfds_dsrs) & set(baseline_dsrs))
        if len(common_seeds) < 2:
            continue

        rfds_vals = [rfds_dsrs[s] for s in common_seeds]
        base_vals = [baseline_dsrs[s] for s in common_seeds]
        diffs = [r - b for r, b in zip(rfds_vals, base_vals)]

        if all(d == 0 for d in diffs):
            wilcoxon_p = 1.0
            wilcoxon_p_two = 1.0
        else:
            wilcoxon_p = float(wilcoxon(rfds_vals, base_vals,
                                        alternative="greater",
                                        method="exact").pvalue)
            wilcoxon_p_two = float(wilcoxon(rfds_vals, base_vals,
                                            alternative="two-sided",
                                            method="exact").pvalue)

        # Job-level McNemar
        b_count = c_count = 0
        for seed in common_seeds:
            rfds_met = {r["job_id"]: r["met"]
                        for r in per_seed_policy[("rfds", seed)]}
            base_met = {r["job_id"]: r["met"]
                        for r in per_seed_policy[(baseline, seed)]}
            for jid in rfds_met:
                if jid in base_met:
                    if rfds_met[jid] and not base_met[jid]:
                        b_count += 1
                    elif base_met[jid] and not rfds_met[jid]:
                        c_count += 1

        mcnemar_p = (
            float(binomtest(b_count, b_count + c_count, 0.5,
                            alternative="two-sided").pvalue)
            if b_count + c_count else 1.0
        )
        pvalues.append(mcnemar_p)

        test_rows.append({
            "comparison": f"rfds_vs_{baseline}",
            "seeds": len(common_seeds),
            "rfds_mean_dsr": round(sum(rfds_vals) / len(rfds_vals), 4),
            f"{baseline}_mean_dsr": round(sum(base_vals) / len(base_vals), 4),
            "wilcoxon_p_one_sided": round(wilcoxon_p, 6),
            "wilcoxon_p_two_sided": round(wilcoxon_p_two, 6),
            "mcnemar_b_rfds_only": b_count,
            "mcnemar_c_baseline_only": c_count,
            "mcnemar_p_two_sided": round(mcnemar_p, 6),
        })

    adjusted = holm(pvalues)
    for row, val in zip(test_rows, adjusted):
        row["mcnemar_p_holm_adjusted"] = round(val, 6)

    # Write CSV outputs
    OUT_DIR.mkdir(exist_ok=True)

    csv_path = OUT_DIR / "statistical_tests_10seeds.csv"
    fields = sorted({k for row in summary_rows for k in row})
    with csv_path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(summary_rows)

    summary_csv = OUT_DIR / "statistical_tests_10seeds_policy_summary.csv"
    pfields = sorted({k for row in policy_summary for k in row})
    with summary_csv.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=pfields)
        writer.writeheader()
        writer.writerows(policy_summary)

    test_csv = OUT_DIR / "statistical_tests_10seeds_tests.csv"
    tfields = sorted({k for row in test_rows for k in row})
    with test_csv.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=tfields)
        writer.writeheader()
        writer.writerows(test_rows)

    # Write human-readable summary
    lines = [
        "Task 5: Statistical evaluation across seeds (SIMULATION)",
        "=" * 60,
        "",
        f"Policies: {', '.join(POLICIES)}",
        f"Seeds: {args.seeds}",
        f"Jobs per seed: {args.jobs}",
        f"Mode: In-memory simulation (no Kubernetes Jobs submitted)",
        f"Timestamp: {datetime.now(timezone.utc).isoformat()}",
        "",
        "Per-policy summary across seeds:",
        "",
    ]
    for row in policy_summary:
        lines.append(
            f'{row["policy"]:7} seeds={row["seeds"]} '
            f'jobs={row["jobs"]} met={row["met"]}/{row["jobs"]} '
            f'DSR={row["mean_dsr"]:.3f} '
            f'CI[{row["dsr_ci_lo"]:.3f},{row["dsr_ci_hi"]:.3f}] '
            f'Jain={row["mean_jain"]:.3f} '
            f'CI[{row["jain_ci_lo"]:.3f},{row["jain_ci_hi"]:.3f}] '
            f'mean_completion={row["mean_completion_seconds"]:.2f}s '
            f'CI[{row["completion_ci_lo"]:.2f},{row["completion_ci_hi"]:.2f}] '
            f'misses={row["misses"]}'
        )

    lines += [
        "",
        "RFDS vs baseline (paired Wilcoxon + job-level McNemar + Holm):",
        "",
    ]
    for row in test_rows:
        lines.append(
            f'{row["comparison"]:14} '
            f'Wilcoxon(2s)={row["wilcoxon_p_two_sided"]:.4f} '
            f'McNemar={row["mcnemar_p_two_sided"]:.4f} '
            f'Holm={row["mcnemar_p_holm_adjusted"]:.4f} '
            f'(b={row["mcnemar_b_rfds_only"]}, c={row["mcnemar_c_baseline_only"]})'
        )

    lines += [
        "",
        "Interpretation: simulation results reflect the scheduling-logic "
        "behavior of RFDS and baselines under identical synthetic workloads. "
        "They are not real Kubernetes measurements. The original five-seed "
        "real-K8s results are preserved in results/statistical_tests.csv.",
    ]
    summary_txt = OUT_DIR / "statistical_tests_10seeds_summary.txt"
    summary_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print()
    print(f"Saved: {csv_path}")
    print(f"Saved: {summary_csv}")
    print(f"Saved: {test_csv}")
    print(f"Saved: {summary_txt}")


if __name__ == "__main__":
    main()

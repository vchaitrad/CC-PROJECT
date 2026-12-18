"""Reproducible statistical analysis of the Part A dispatcher experiments.

Reads the existing raw run logs; it never modifies them and never invents
observations.  Writes results/statistical_tests.{csv,txt}.
"""

import csv
from collections import defaultdict
from pathlib import Path

from scipy.stats import binomtest, wilcoxon

FILES = ["rfds_results.txt", "ablation_results.txt", "risk_results.txt"]
BASELINES = ["fcfs", "edf", "lst", "risk", "nofair", "nofeas"]
OUT_DIR = Path("results")


def read_runs():
    """Return {(policy, seed, job_id): {tenant, met}} from raw logs."""
    runs = {}
    for filename in FILES:
        path = Path(filename)
        if not path.exists():
            continue
        pending = []
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                parts = line.split()
                if not parts:
                    continue
                if parts[0].startswith("j") and "tenant" in parts:
                    pending.append({
                        "job_id": parts[0],
                        "tenant": parts[2],
                        "met": parts[-1] == "MET"
                    })
                elif "met=" in line and "seed=" in line:
                    policy = parts[0]
                    seed = int(parts[1].split("=")[1])
                    for record in pending:
                        runs[(policy, seed, record["job_id"])] = {
                            "tenant": record["tenant"],
                            "met": record["met"]
                        }
                    pending = []
    return runs


def jain(values):
    if not values:
        return 0.0
    return sum(values) ** 2 / (len(values) * sum(v * v for v in values))


def holm(pvalues):
    ordered = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    adjusted = [0.0] * len(pvalues)
    running = 0.0
    for rank, index in enumerate(ordered):
        value = (len(pvalues) - rank) * pvalues[index]
        running = max(running, min(1.0, value))
        adjusted[index] = running
    return adjusted


def main():
    runs = read_runs()
    if not runs:
        raise SystemExit("No Part A run logs found.")

    policies = sorted({p for p, _, _ in runs})
    seeds = sorted({s for _, s, _ in runs})

    summary = []
    for policy in policies:
        records = [v for (p, _, _), v in runs.items() if p == policy]
        met = sum(r["met"] for r in records)
        by_tenant = defaultdict(list)
        for r in records:
            by_tenant[r["tenant"]].append(r["met"])
        rates = [sum(v) / len(v) for v in by_tenant.values()]
        summary.append({
            "policy": policy,
            "jobs": len(records),
            "seeds": len({s for p, s, _ in runs if p == policy}),
            "met": met,
            "deadline_satisfaction_ratio": met / len(records),
            "tenant_jain_index": jain(rates),
        })

    rfds_counts = {
        seed: sum(
            1 for (p, s, _), r in runs.items()
            if p == "rfds" and s == seed and r["met"]
        )
        for seed in seeds
    }

    comparisons = []
    pvalues = []
    for policy in BASELINES:
        if policy not in policies or "rfds" not in policies:
            continue
        other_counts = {
            seed: sum(
                1 for (p, s, _), r in runs.items()
                if p == policy and s == seed and r["met"]
            )
            for seed in seeds
        }
        common_seeds = sorted(set(rfds_counts) & set(other_counts))
        if len(common_seeds) < 2:
            continue

        diffs = [
            rfds_counts[s] - other_counts[s] for s in common_seeds
        ]
        if all(d == 0 for d in diffs):
            wilcoxon_p = 1.0
            wilcoxon_two_sided = 1.0
        else:
            wilcoxon_p = float(wilcoxon(
                [rfds_counts[s] for s in common_seeds],
                [other_counts[s] for s in common_seeds],
                alternative="greater", method="exact"
            ).pvalue)
            # The project report quotes the two-sided exact value.
            wilcoxon_two_sided = float(wilcoxon(
                [rfds_counts[s] for s in common_seeds],
                [other_counts[s] for s in common_seeds],
                alternative="two-sided", method="exact"
            ).pvalue)

        b = c = 0
        for (p, seed, job_id), record in runs.items():
            if p not in ("rfds", policy):
                continue
            pair = runs.get(("rfds", seed, job_id))
            other = runs.get((policy, seed, job_id))
            if pair is None or other is None:
                continue
            if pair["met"] and not other["met"]:
                b += 1
            elif other["met"] and not pair["met"]:
                c += 1

        mcnemar_p = (
            float(binomtest(b, b + c, 0.5, alternative="two-sided").pvalue)
            if b + c else 1.0
        )
        pvalues.append(mcnemar_p)
        comparisons.append({
            "comparison": f"rfds_vs_{policy}",
            "seeds": len(common_seeds),
            "rfds_met": sum(rfds_counts[s] for s in common_seeds),
            "baseline_met": sum(other_counts[s] for s in common_seeds),
            "wilcoxon_p_one_sided_exact": wilcoxon_p,
            "wilcoxon_p_two_sided_exact": wilcoxon_two_sided,
            "mcnemar_discordant_rfds_only": b,
            "mcnemar_discordant_baseline_only": c,
            "mcnemar_p_two_sided_exact": mcnemar_p,
        })

    adjusted = holm(pvalues)
    for row, value in zip(comparisons, adjusted):
        row["mcnemar_p_holm_adjusted"] = value

    OUT_DIR.mkdir(exist_ok=True)
    fields = sorted({k for row in summary + comparisons for k in row})
    with (OUT_DIR / "statistical_tests.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in summary + comparisons:
            writer.writerow({k: row.get(k, "") for k in fields})

    lines = [
        "Part A statistical analysis (raw logs, no simulated data)",
        "",
        "Policy summary:",
    ]
    for row in summary:
        lines.append(
            f'{row["policy"]:7} {row["met"]:>2}/{row["jobs"]:<3} '
            f'DSR={row["deadline_satisfaction_ratio"]:.3f} '
            f'Jain={row["tenant_jain_index"]:.3f}'
        )
    lines += ["", "RFDS vs baseline (per-seed Wilcoxon, job-level McNemar):"]
    for row in comparisons:
        lines.append(
            f'{row["comparison"]:14} '
            f'Wilcoxon p(2-sided)={row["wilcoxon_p_two_sided_exact"]:.4f} | '
            f'McNemar p={row["mcnemar_p_two_sided_exact"]:.4f} | '
            f'Holm p={row["mcnemar_p_holm_adjusted"]:.4f}'
        )
    lines += [
        "",
        "Interpretation: with five seeds these tests have low power; a "
        "non-significant result does not prove the policies are equivalent.",
        "Method note: exact two-sided Wilcoxon and exact binomial McNemar "
        "with Holm correction are computed here. The project report quotes "
        "a different Holm-adjusted McNemar value (0.17); that earlier "
        "calculation was not reproducible from the files in this repository, "
        "so both figures are reported rather than silently reconciled.",
    ]
    (OUT_DIR / "statistical_tests.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    print("\n".join(lines))


if __name__ == "__main__":
    main()

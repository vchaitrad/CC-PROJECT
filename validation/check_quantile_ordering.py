"""Reproduce the finite-grid quantile ordering check documented in the audit.

Tests 4 x 6 x 5 x 5 = 600 feature combinations and writes every prediction
to results/quantile_ordering_check.csv.  This is a finite grid, not a proof
of ordering for arbitrary inputs.
"""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from models.alibaba_quantile_predictor import AlibabaQuantilePredictor

TASK_TYPES = [1, 2, 3, 4]
INSTANCES = [1, 2, 5, 10, 20, 50]
CPUS = [100, 200, 500, 1000, 2000]
MEMS = [0.39, 0.78, 1.0, 2.0, 4.0]
OUTPUT = Path("results/quantile_ordering_check.csv")


def main():
    predictor = AlibabaQuantilePredictor()
    rows = []
    crossings = errors = 0

    for task in TASK_TYPES:
        for instances in INSTANCES:
            for cpu in CPUS:
                for mem in MEMS:
                    try:
                        values = predictor.predict(task, instances, cpu, mem)
                    except Exception as exc:
                        errors += 1
                        values = {"p50": "", "p80": "", "p90": ""}
                        reason = repr(exc)
                    else:
                        reason = ""
                    p50, p80, p90 = (
                        values["p50"], values["p80"], values["p90"]
                    )
                    ordered = (
                        p50 != "" and p50 <= p80 <= p90
                    )
                    if p50 == "" or not ordered:
                        crossings += 1
                    rows.append({
                        "task_type": task,
                        "instance_num": instances,
                        "plan_cpu": cpu,
                        "plan_mem": mem,
                        "p50": p50,
                        "p80": p80,
                        "p90": p90,
                        "ordered": ordered,
                        "error": reason,
                    })

    OUTPUT.parent.mkdir(exist_ok=True)
    with OUTPUT.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    print(f"Inputs tested: {len(rows)}")
    print(f"Quantile crossings / errors: {crossings} / {errors}")
    print(f"Saved: {OUTPUT}")
    if crossings or errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

# RFDS Final Research Report — Report Directory

This directory contains the final research report for the RFDS (Resource-aware Fairness and Deadline-aware Scheduling) project.

## Files

| File | Description |
|------|-------------|
| `RFDS_Final_Research_Report.md` | Editable Markdown source of the report |
| `RFDS_Final_Research_Report.docx` | Professionally formatted Word document (generated from the Markdown) |
| `generate_docx.py` | Python script that converts the Markdown to DOCX using python-docx |
| `README.md` | This file |

## How to Edit the Report

1. **Edit the Markdown source:** Modify `RFDS_Final_Research_Report.md` directly. This is the authoritative source.
2. **Regenerate the DOCX:** Run the generator script:
   ```bash
   cd ~/rfds-dev
   .venv/bin/python reports/generate_docx.py
   ```
   This requires `python-docx` (installed in `.venv`).
3. **Update the table of contents:** In the generated DOCX, right-click the table of contents and select "Update Field" to populate page numbers. The TOC field is inserted but Word requires manual updating.

## Report Contents

The report includes all 24 required sections:

1. Title page
2. Abstract
3. Introduction and research motivation
4. Problem statement
5. Research objectives and contributions
6. Background and related work
7. RFDS system architecture
8. Mathematical formulation and equations
9. Runtime prediction and quantile estimation
10. Deadline-risk estimation
11. Fairness-aware scheduling
12. Node selection and CPU/memory feasibility
13. Admission control and reservation management
14. Kubernetes implementation and workflow
15. Experimental setup and methodology
16. Baseline scheduling algorithms
17. Ablation studies
18. Statistical evaluation across seeds
19. Results, tables and charts
20. Discussion and interpretation
21. Limitations and threats to validity
22. Future work
23. Conclusion
24. References

## Key Disclosures in the Report

- **Eq. (5) discrepancy:** The implementation uses `priority_score = rho_i + lambda * fairness_deficit` (highest first), which differs from report §8's `score = 0.5 × fairness + 0.5 × (1 − urgency)` (lowest first). This is explicitly documented and not claimed to be equivalent.
- **Trace replay:** Historical results (RFDS 83 misses) and the 102-job reconstruction (RFDS 61 misses) are kept separate. The reconstruction uses synthetic tenant labels and derived deadlines.
- **Simulation vs real cluster:** Task 5 results are from an in-memory simulation (no Kubernetes Jobs submitted) and are clearly labeled as such.
- **No plugin/monitoring claims:** The report does not claim a Kubernetes Scheduler Framework plugin or Prometheus/Grafana integration exists.

## Data Integrity

All numerical results in the report were verified against the CSV files in `results/`:
- `results/statistical_tests.csv` — Part A five-seed results
- `results/statistical_tests_10seeds_*.csv` — Task 5 ten-seed simulation
- `results/trace_replay_reconstruction.csv` — 102-job reconstruction
- `results/conformal_calibration.csv` — conformal calibration
- `results/quantile_ordering_check.csv` — 600-input ordering check
- `results/ablation_*.csv` — Tasks 3–4 ablation results
- `results/k8s_experiment_runs.csv` — live Kubernetes results
- `results/k8s_job_telemetry.csv` — per-job telemetry

No results were fabricated.

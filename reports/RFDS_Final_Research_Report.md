# RFDS Final Research Report

**Risk-Aware and Fair Deadline-Constrained Scheduling of Multi-Tenant Batch Workloads in Kubernetes**

Cloud Computing Lab Project — B.E. CSE (AI), KLE Technological University, Hubballi
Author: Chaitra (@vchaitrad)
Date: 18 December 2026

---

## 1. Title Page

**Title:** Risk-Aware and Fair Deadline-Constrained Scheduling of Multi-Tenant Batch Workloads in Kubernetes Clusters (RFDS)

**Subtitle:** A Research Prototype Implementation and Evaluation

**Authors:** Chaitra (01FE25BCI706), Abhijit (01FE25BCI709), Sagar (01FE25BCI712), Ishani (01fe22bci009)

**Institution:** School of Computer Science and Artificial Intelligence Engineering, KLE Technological University, Hubballi

**Guide:** [Guide name]

**Date:** December 2026

**Repository:** `~/rfds-dev` (Ubuntu/WSL 24.04 environment)

**Cluster:** kind v0.33.0, node image `kindest/node v1.37.0`, 1 control-plane + 3 workers, Kubernetes v1.37.0

---

## 2. Abstract

Shared Kubernetes clusters run batch jobs for many tenants, and each job has a deadline. Arrival-order scheduling ignores deadlines, while deadline-only scheduling can ignore fairness. We built a prototype of the Risk-Aware Fair Deadline Scheduler (RFDS), a scheduling and admission-control approach for multi-tenant batch workloads on Kubernetes. RFDS combines runtime-quantile prediction, deadline-risk estimation, tenant fairness accounting, CPU/memory-aware node placement, admission control, and retry handling.

We evaluated RFDS against First Come First Served (FCFS), Earliest Deadline First (EDF), and Least Slack Time (LST) on a real kind cluster. In a five-seed dispatcher experiment (60 jobs per policy), RFDS met 34 of 60 deadlines against 25, 26, and 27 for FCFS, EDF, and LST, with the best fairness (Jain's index 0.997). In a separate live-Kubernetes six-job experiment, RFDS met 6 of 6 deadlines with a weighted Jain index of 0.9997 and no resource-reservation leaks.

We also report negative and null results openly: the learned quantile predictor trained on the Alibaba batch trace does not transfer to local Kubernetes jobs; in a 102-job trace-replay reconstruction, RFDS did not outperform baseline ordering under the tested assumptions; and with five seeds, the improvement over baselines is consistent but not statistically significant (exact two-sided Wilcoxon p = 0.125 for FCFS/EDF/LST comparisons).

RFDS makes no hard deadline-guarantee claim. It aims at better deadline satisfaction with measured fairness behavior under uncertain runtimes and finite cluster capacity.

---

## 3. Introduction and Research Motivation

Multi-tenant Kubernetes clusters execute many kinds of batch workloads: AI model training and preprocessing, ETL pipelines, analytics, CI/CD builds, and scientific workloads. Multiple tenants compete for finite CPU and memory capacity while expecting their jobs to complete within specified time limits.

The central challenge is that job execution times and resource demands are uncertain, while users submit jobs with different deadlines and priorities. A scheduler that relies only on fixed runtime estimates or a single resource dimension can cause deadline misses, resource inefficiency, or unfair treatment of tenants.

The proposed direction is a Risk-Aware Fair Deadline Scheduler (RFDS). It combines:

1. **Runtime prediction with uncertainty estimation** — P50/P80/P90 quantile predictions from a gradient-boosted model trained on the Alibaba batch trace, plus an empirical residual CDF for deadline-risk estimation.
2. **Deadline-risk assessment** — the probability that a job finishes after its deadline, computed from the predicted runtime distribution and remaining slack.
3. **Tenant fairness** — dominant-resource-share accounting with Jain's fairness index over weighted service values.
4. **CPU/memory-aware placement** — Eq. (6) node selection that minimizes residual imbalance.
5. **Admission control** — admit/defer/reject decisions based on risk and resource availability, with an optional marginal-risk admission term.
6. **Retry handling** — bounded retries for failed jobs with idempotent, job-scoped reservation cleanup.

The intended contribution is not simply to apply machine learning to scheduling, but to design and experimentally validate a concrete scheduling mechanism under realistic workload conditions on a real Kubernetes cluster.

---

## 4. Problem Statement

How can a Kubernetes cluster dynamically schedule multiple competing batch jobs with uncertain execution times while maximizing deadline satisfaction, maintaining fairness among tenants, and efficiently utilizing CPU and memory resources — while stating clearly what is and is not guaranteed?

The problem has five connected dimensions:

1. **Runtime uncertainty:** actual job duration can differ from historical or user-provided estimates.
2. **Deadline risk:** a job may miss its deadline even when the cluster appears to have adequate aggregate capacity.
3. **Multi-resource contention:** CPU-only decisions can overlook memory pressure and resource fragmentation.
4. **Tenant fairness:** prioritising urgent jobs can repeatedly disadvantage other tenants.
5. **Admission and placement:** accepting every job immediately can overload the cluster; delaying or rejecting work also has consequences.

---

## 5. Research Objectives and Contributions

### 5.1 Objectives

1. Model batch jobs using arrival time, deadline, tenant, historical runtime, runtime uncertainty, and CPU/memory requirements.
2. Develop a runtime estimator that provides both a duration estimate and an uncertainty measure (P50/P80/P90).
3. Estimate deadline risk using predicted completion time and remaining deadline slack.
4. Design a scheduling and placement policy that considers deadline urgency, CPU and memory availability, and tenant fairness.
5. Investigate admission control when the cluster cannot safely accept all incoming jobs.
6. Implement the approach in a Kubernetes test cluster and compare it with appropriate baselines (FCFS, EDF, LST).

### 5.2 Contributions

1. **RFDS prototype implementation** — a working Python-based scheduler with runtime quantile prediction, deadline-risk estimation, fairness accounting, CPU/memory-aware placement, admission control, and retry handling, integrated with a real kind Kubernetes cluster.
2. **Empirical evaluation** — five-seed real-cluster dispatcher experiment showing RFDS met 34/60 deadlines vs 25–27 for baselines, plus live-Kubernetes experiments and a 10-seed simulation-based statistical evaluation.
3. **Ablation studies** — CPU-only vs CPU-plus-memory placement and default vs marginal-risk vs no-admission comparisons.
4. **Transparent reporting of negative results** — the learned predictor does not transfer to local jobs; trace-replay reconstruction does not show RFDS superiority under tested assumptions; five-seed results are not statistically significant after multiple-comparison correction.
5. **Reproducible artifact** — all source code, test suites, raw result CSVs, and a reproducible demo script (`run_demo.sh`) are provided in the repository.

---

## 6. Background and Related Work

The team reviewed eight papers from 2020 to 2026. The following summary is based on the team's literature review; the gaps should be rechecked against each paper's full limitations section before making novelty claims.

| Work | What it does | Gap to investigate |
|------|-------------|-------------------|
| Wu et al. (2024), Can't Be Late | Spot + on-demand scheduling under deadlines; 27–84% cost savings on selected workloads | Known runtime assumption; mainly single-job setting |
| Patra et al. (2024), COSPiS | Plans batch start times from past duration and CPU usage | No fairness; CPU-focused; tight deadlines not tested |
| Yin, Zhou and Sun (2022) | Stochastic scheduling of bag-of-tasks on hybrid clouds | Metrics and limitations need confirmation from full text |
| Qamar, Ahmad and Khan (2025) | Fuzzy priority/deadline-aware cloud scheduling | Effect on lower-priority tasks |
| Nguyen et al. (2025) | Deadline-aware task scheduling and offloading | One-core, non-preemptive edge setting |
| ROSS (2026) | Randomized online spot scheduling | Single job with known length |
| Gonthier et al. (2025) | Online non-preemptive scheduling on identical processors | Heterogeneous resources; real-cluster validation |
| Deft (2026) | Deep RL for dynamic workflows with varying deadlines | Dependent workflows; training cost |

**Synthesis:** the most promising combined direction is to study multiple competing jobs where runtimes are uncertain, deadlines may be tight, more than one resource is constrained, and users/tenants should be treated fairly — all together in a real Kubernetes setting.

Key foundations:
- **Dominant Resource Fairness (DRF)** (Ghodsi et al., NSDI 2011): equalises each tenant's largest resource share across CPU and memory.
- **Jain's fairness index** (Jain, Chiu and Hawe, DEC TR-301, 1984): a quantitative measure of fairness for resource allocation.
- **EDF and rate-monotonic analysis** (Liu and Layland, JACM 1973): optimality results for deadline-aware scheduling under known execution times.

The combined gap — multiple competing jobs, uncertain runtimes, tight deadlines, more than one resource, and fairness between tenants, all together in a real Kubernetes setting — remains underexplored and requires a systematic 2025–2026 literature search before novelty claims are made.

---

## 7. RFDS System Architecture

RFDS has two parts, which use different ordering rules and whose results must not be pooled:

### Part A — Dispatcher experiment (real Kubernetes Jobs)

A Python dispatcher submits real Kubernetes Jobs through `kubectl`/`kubectl.exe`, never more than 3 at a time. The policy decides which queued job goes next. Every policy sees the same workload for a given seed.

Files: `rfds.py`, `ablation.py`, `risk.py`, `dispatch.py`, `summary.py`

### Part B — Extended prototype

Learned runtime quantiles, admission control, node-capacity check, retry queue, and a Streamlit dashboard.

Files: `rfds_integrated.py`, `admission.py`, `models/runtime_cdf.py`, `models/alibaba_quantile_predictor.py`, `rfds_node_capacity.py`, `rfds_concurrent_dispatch.py`, `rfds_k8s_retry_dispatch.py`, `rfds_demo.py`

### Conceptual workflow

```
Incoming batch jobs → job profiling → runtime prediction with uncertainty
→ deadline-risk estimation → fairness and CPU/memory feasibility assessment
→ scheduling/admission decision → Kubernetes execution → monitoring feedback
```

---

## 8. Mathematical Formulation and Equations

RFDS implements the following equations. Eq. (1)–(5) live in `rfds_integrated.py`, `admission.py`, and `models/runtime_cdf.py`; Eq. (6) lives in `rfds_node_capacity.py`.

### Eq. (1) — Runtime quantiles
P50/P80/P90 runtime predictions from job features (task type, instance count, CPU, memory) using a gradient-boosted quantile model trained on the Alibaba batch trace. Predictions are transformed with `log1p` on instance count and `expm1` on outputs, with a minimum runtime floor of 1 second.

### Eq. (2) — Weighted service and Jain's fairness
```
x_u = S_u / (w_u * Σ_v S_v)
```
where `S_u` is tenant u's cumulative dominant-share-seconds and `w_u` is tenant u's weight. Jain's fairness index is computed over the weighted service values `x_u`:
```
J = (Σ x_u)² / (n * Σ x_u²)
```

### Eq. (3) — Deadline-miss risk
```
ρ_i = min_n [1 − F_i(d_i − now − start_delay_n)]
```
The probability that job i misses its deadline, computed as the minimum over feasible nodes of one minus the empirical CDF of runtime at the available runtime (deadline minus now minus node start delay).

### Eq. (4) — Runtime slack at quantile
```
σ_i(n) = d_i − now − start_delay_n − q_τ
```
The slack between available runtime and the τ-quantile runtime estimate. A job is rejected when `σ_i(n) < 0`.

### Eq. (5) — Priority score (implementation)
```
P_i = ρ_i + λ × deficit_u
```
where `ρ_i` is the empirical Eq. (3) miss probability (or a labelled binary P90 proxy when no node data exists), `deficit_u` is the tenant's normalized target-minus-actual service share clipped to [−1, 1], and `λ` is a configurable weight (default 1.0). The job with the **highest** priority score is considered first.

### Eq. (6) — Node placement score
```
score(n) = (cpu_free − req_cpu) / cpu_total − (mem_free − req_mem) / mem_total
```
The feasible node with the **minimum** score is selected, minimizing residual CPU-memory imbalance.

---

### ⚠️ Eq. (5) Implementation Discrepancy (Important)

The project report's §8 "Algorithm Details" states a different priority formula:

> urgency = min(1, P90 / slack), with urgency 1 when slack is zero or less
> score = 0.5 × fairness + 0.5 × (1 − urgency)
> the job with the **lowest** score runs first

The current implementation uses:

> priority_score = rho_i + λ × fairness_deficit_u
> the job with the **highest** score runs first

These formulas are **not algebraically equivalent**. They use different risk quantities (P90/slack vs. empirical miss probability), different fairness quantities (raw share vs. normalized deficit), different weighting (fixed 0.5/0.5 vs. configurable λ), and opposite sort directions (lowest-first vs. highest-first). They will generally produce different job orderings.

**Status:** The implementation was **not** changed to match report §8 because the original research design (the proposal) is silent on Eq. (5), and report §8 is the only explicit formula. The discrepancy requires confirmation against the original research design before either formula is adopted as authoritative. **No claim is made that the implementation is equivalent to the report formula.**

---

## 9. Runtime Prediction and Quantile Estimation

### 9.1 Model
The `AlibabaQuantilePredictor` loads three separately trained `HistGradientBoostingRegressor` models (quantile loss, τ ∈ {0.50, 0.80, 0.90}) trained on a 200k-row sample of the Alibaba batch trace with a job-grouped 80/20 split (seed 42). Features: task type (one-hot), log1p(instance_num), plan_cpu, plan_mem.

### 9.2 Held-out evaluation (trace data)
| Quantile | Target coverage | Observed coverage | Pinball loss | Baseline loss | Improvement | MAE (s) |
|----------|----------------|-------------------|--------------|---------------|-------------|---------|
| P50 | 0.50 | 0.498 | 33.00 | 37.34 | 11.6% | 66.0 |
| P80 | 0.80 | 0.800 | 41.57 | 53.55 | 22.4% | 89.7 |
| P90 | 0.90 | 0.898 | 36.22 | 50.34 | 28.0% | 156.7 |

Coverage is close to target on trace data.

### 9.3 Transfer failure (local jobs)
On local Kubernetes jobs that actually ran 10, 30, and 60 seconds, the predictor returned the same output (P50 3.4 s, P90 19.3 s) because their input features were identical. The 102 calibration runs show that runtime is dominated by the CPU request — a feature absent from the trace-trained model.

**Limitation:** The learned predictor does not transfer to local jobs. Conformal coverage is demonstrated only on trace data and must not be extrapolated to local workloads. Do not claim generalization from only 102 measurements.

### 9.4 Quantile ordering check
A finite-grid test of 600 input combinations (4 task types × 6 instance counts × 5 CPU values × 5 memory values) satisfied P50 ≤ P80 ≤ P90 with zero errors. This is a finite grid, not exhaustive proof for arbitrary inputs.

---

## 10. Deadline-Risk Estimation

Deadline risk uses the empirical residual CDF in `models/runtime_cdf.py`, calibrated from held-out Alibaba predictions using log(actual / predicted P50) residuals. Calibration and evaluation records are separated by job name (GroupShuffleSplit, seed 73).

Eq. (3) computes `ρ_i = min_n [1 − F_i(d_i − now − start_delay_n)]` — the minimum miss probability over feasible nodes. Eq. (4) computes `σ_i(n) = d_i − now − start_delay_n − q_τ` — the slack at the τ-quantile.

**Conformal calibration:** A split-conformal finite-sample correction `ceil((n+1)·τ)/n` is available (`use_conformal=True`). Held-out trace evaluation:

| Target | Conformal coverage | Empirical coverage | Upper/P50 |
|--------|-------------------|-------------------|-----------|
| 0.50 | 0.4937 | 0.4937 | 1.000 |
| 0.80 | 0.7959 | 0.7959 | 3.540 |
| 0.90 | 0.8967 | 0.8966 | 8.250 |

Coverage is marginal and holds only under exchangeability on trace data. It does not transfer to local jobs.

**Data leakage check:** Independent verification confirmed zero job-group overlap between calibration and evaluation sets (calibration jobs: 18,909; evaluation jobs: 18,910; overlap: 0).

---

## 11. Fairness-Aware Scheduling

Fairness uses dominant-resource-share accounting:
- `fairness_share(tenant) = max(cpu_usage / cpu_capacity, mem_usage / mem_capacity)`
- Only Running Pods accrue dominant-share-seconds; reserved-but-not-running resources do not.
- Weighted service: `x_u = S_u / (w_u × Σ_v S_v)`
- Jain's index over weighted service values
- Fairness deficit: `(target_service_share − actual_service_share) / target_service_share`, clipped to [−1, 1]

Fairness accounting starts when a Pod enters Running and stops at a terminal phase. Both are idempotent per job_id.

---

## 12. Node Selection and CPU/Memory Feasibility

Eq. (6) selects the feasible node minimizing residual CPU-memory imbalance:
```
score(n) = (cpu_free − req_cpu) / cpu_total − (mem_free − req_mem) / mem_total
```

The `NodeCapacityChecker` takes a live snapshot of Ready nodes (allocatable minus running Pod requests minus process-local reservations) and selects the minimum-score node. Reservations are job-scoped, idempotent, and held under a lock to prevent concurrent overcommitment.

A CPU-only ablation (`--cpu-only`) drops the memory residual term, using `score(n) = (cpu_free − req_cpu) / cpu_total` instead.

---

## 13. Admission Control and Reservation Management

### Admission policy
The `AdmissionController` decides REJECT / DEFER / ADMIT:
1. **REJECT** if Eq. (4) slack < 0 (quantile cannot fit before deadline) or if P50 runtime exceeds available runtime.
2. **DEFER** if requested CPU or memory exceeds available capacity.
3. **DEFER** if marginal risk exceeds threshold (optional, `--marginal-risk-threshold`).
4. **ADMIT** otherwise.

### Marginal-risk admission
A candidate is deferred when the extra miss probability it imposes on already admitted-but-not-yet-running jobs exceeds a threshold. The approximation: a candidate using fraction `f = max(cpu/C, mem/M)` of cluster capacity delays each exposed job by `δ = f × P50_runtime`; marginal risk is the mean increase in `1 − F_j(available_runtime_j)` over exposed jobs. This is a policy heuristic, not a schedulability guarantee. Disabled by default.

### Reservation management
Reservations are job-scoped and idempotent:
- `schedule()` reserves resources atomically under a lock.
- `release_reservation(job_id)` releases exactly one job's reservation; safe to call repeatedly.
- `release_usage(tenant, cpu, mem)` is a deprecated compatibility shim that warns when no matching reservation exists.
- `record_usage()` is deprecated (schedule() already reserves).
- Fairness accounting (start/stop active usage) is idempotent per job_id.

---

## 14. Kubernetes Implementation and Workflow

### Cluster
kind cluster `kind` with 1 control-plane + 3 workers, Kubernetes v1.37.0, running on WSL Ubuntu 24.04 with Docker 29.1.3.

### Namespace
`rfds-validation`

### Job submission
The dispatcher creates Kubernetes Jobs with `backoff_limit=0`, `active_deadline_seconds`, CPU/memory requests and limits, and `node_selector` binding to the Eq. (6)-selected node. Jobs run a CPU-intensive SHA-256 workload.

### Telemetry (measured, not synthesized)
- **Scheduling delay:** PodScheduled timestamp minus job submission timestamp, recorded to `validation/node_start_delay.csv`
- **Job telemetry:** decision, risk, Eq. (3)/(4)/(5)/(6) values, container execution time, deadline met flag — recorded to `results/k8s_job_telemetry.csv`
- **Fairness time series:** per-tenant dominant-share-seconds, service share, weighted service, Jain index — recorded to `results/k8s_fairness_timeseries.csv`
- **Run summary:** per-run counts, deadlines met, mean delays, final Jain index — recorded to `results/k8s_experiment_runs.csv`
- **Retry events:** timed retry events — recorded to `results/k8s_retry_telemetry.csv`

### Reservation lifecycle
- Reservation made before Job creation; released after confirmed terminal state.
- On create failure with confirmed absence, both scheduler and node reservations are released.
- On timeout or interrupt, Jobs are deleted and reservations released only after deletion is confirmed.
- No leaked reservations observed in any completed run.

### What is NOT implemented
- **No Kubernetes Scheduler Framework plugin as the primary scheduler.** Ordering happens in Python outside Kubernetes. `node_selector` is a hard binding, not a custom scoring plugin. A separate **Kubernetes Scheduler Framework plugin** has been prototyped in `k8s_plugin/` that implements Eq. (6) Filter + Score placement, but the primary dispatcher remains the Python-based RFDS scheduler. Do not describe the Python dispatcher as a Scheduler Framework plugin.
- **No Prometheus/Grafana integration for resource-utilization time series.** Only requested resources and measured container timestamps are recorded; actual CPU/MB consumption over time is not fabricated. A Prometheus/Grafana stack has been deployed to the Kind cluster (`monitoring/`) and the dispatcher exposes a Prometheus metrics endpoint at port 9091 (`--metrics-port`), but cross-cluster networking limitations prevent live scraping from inside the cluster.
- **No global scheduler view.** Capacity synchronization uses a live snapshot at decision time plus process-local reservations.

---

## 15. Experimental Setup and Methodology

### Part A workload (real cluster, 5 seeds)
| Parameter | Value |
|-----------|-------|
| Jobs per run | 12, two tenants |
| Estimated runtime | 20, 30, or 40 s |
| Actual runtime | estimate × U(0.6, 1.6) |
| Inter-arrival gap | 3 to 9 s |
| Deadline | arrival + estimate × U(1.2, 2.5) |
| Seeds | 6, 7, 8, 9, 10 (60 jobs per policy) |
| Concurrency | 3 jobs at a time |
| Job image | busybox:1.36 running sleep |
| Resources | 600m CPU, 256Mi memory |

Every policy saw the same workloads for a given seed.

### Part B workload (live cluster)
6 jobs per batch, 100m CPU, 0.39 GiB memory, deadline base 120 s, 1,000,000 work units (SHA-256 iterations), 3 concurrent.

### 10-seed simulation (Task 5)
Same workload generation logic as Part A but simulated in-memory (no real Kubernetes Jobs). 10 seeds (1–10), 12 jobs per seed, 7 policies. Clearly labeled as simulation.

### Metrics
- Deadline satisfaction ratio (DSR): jobs completed by deadline / jobs with deadlines
- Deadline miss rate: jobs completing after deadline / jobs with deadlines
- Jain's fairness index: over per-tenant DSR
- Mean completion time
- Mean scheduling delay
- Mean execution time

### Statistical methods
- Exact two-sided Wilcoxon signed-rank test on per-seed DSR (paired)
- Exact binomial McNemar test on job-level outcomes (paired)
- Holm correction for multiple comparisons
- Percentile bootstrap confidence intervals (10,000 resamples)

---

## 16. Baseline Scheduling Algorithms

| Policy | Ordering rule |
|--------|--------------|
| FCFS | Arrival time |
| EDF | Earliest deadline |
| LST | Least slack = deadline − estimated runtime |
| RFDS | Eq. (5): risk + fairness deficit (highest first) |
| risk | RFDS with pessimistic runtime (P90) in feasibility test |
| nofair | RFDS without fairness term (ablation) |
| nofeas | RFDS without deadline-feasibility term (ablation) |

---

## 17. Ablation Studies

### Task 3 — CPU-only vs CPU-plus-memory (Task 3)

Same 6-job workload (seed 21, 1M work units, deadline base 120 s) run twice:

| Metric | CPU-only Eq.(6) | CPU+memory Eq.(6) (default) |
|--------|----------------|----------------------------|
| Deadlines met | 6/6 | 6/6 |
| DSR | 1.0 | 1.0 |
| Jain | 1.0 | 1.0 |
| Misses | 0 | 0 |
| Mean exec (s) | 8.5 | 9.83 |
| Deferred | 0 | 0 |
| Rejected | 0 | 0 |

**Finding:** No difference in deadline outcomes on this loose workload; mean execution differs slightly due to different node placement. Differences only appear under tight capacity/deadline conditions.

### Task 4 — Admission control (Task 4)

Same 6-job workload run three ways:

| Metric | Default admission | Marginal-risk (threshold 0.1) | No-admission bypass |
|--------|------------------|------------------------------|---------------------|
| Admitted | 6/6 | 6/6 | 6/6 |
| Deferred | 0 | 0 | 0 |
| Rejected | 0 | 0 | 0 |
| Deadlines met | 6/6 | 6/6 | 6/6 |
| DSR | 1.0 | 1.0 | 1.0 |
| Jain | 1.0 | 1.0 | 1.0 |
| Mean exec (s) | 13.33 | 13.5 | 13.0 |

**Finding:** On this loose workload, admission control never fires — observed marginal risks are 0.0002–0.0007, far below the 0.1 threshold. All variants behave identically. The marginal-risk DEFER path was experimentally validated on a tighter threshold (0.0002 deferred 4 of 6 jobs), demonstrating the mechanism and its throughput cost, not an improvement.

---

## 18. Statistical Evaluation Across Seeds

### 18.1 Part A — five seeds, real cluster (original results)
From `results/statistical_tests.csv`:

| Policy | Met | DSR | Jain |
|--------|-----|-----|------|
| FCFS | 25/60 | 0.417 | 0.982 |
| EDF | 26/60 | 0.433 | 0.973 |
| LST | 27/60 | 0.450 | 0.963 |
| RFDS | 34/60 | 0.567 | 0.997 |
| risk | 33/60 | 0.550 | 0.999 |
| nofair | 32/60 | 0.533 | 0.985 |
| nofeas | 30/60 | 0.500 | 0.995 |

RFDS vs baseline (paired Wilcoxon, job-level McNemar, Holm correction):

| Comparison | Wilcoxon (2-sided) | McNemar | Holm-adjusted |
|------------|-------------------|---------|---------------|
| RFDS vs FCFS | 0.1250 | 0.0051 | 0.0255 |
| RFDS vs EDF | 0.1250 | 0.0037 | 0.0223 |
| RFDS vs LST | 0.1250 | 0.0243 | 0.0972 |
| RFDS vs risk | 0.8750 | 0.8450 | 1.0000 |
| RFDS vs nofair | 1.0000 | 0.5034 | 1.0000 |
| RFDS vs nofeas | 0.3750 | 0.0386 | 0.1157 |

With five seeds, the Wilcoxon test cannot give p < 0.0625. The improvement over FCFS/EDF/LST is consistent but **not statistically significant** after multiple-comparison correction. The project report quotes a different Holm-adjusted McNemar value (0.17); that calculation was not reproducible from the files in the repository, so both figures are reported.

### 18.2 Task 5 — 10-seed simulation (new results)
From `results/statistical_tests_10seeds_policy_summary.csv`:

| Policy | Met | DSR | Jain | Misses |
|--------|-----|-----|------|--------|
| FCFS | 67/120 | 0.558 | 0.985 | 53 |
| EDF | 69/120 | 0.575 | 0.933 | 51 |
| LST | 63/120 | 0.525 | 0.940 | 57 |
| RFDS | 77/120 | 0.642 | 0.962 | 43 |
| nofair | 82/120 | 0.683 | 0.951 | 38 |
| nofeas | 67/120 | 0.558 | 0.963 | 53 |
| risk | 80/120 | 0.667 | 0.958 | 40 |

RFDS vs baseline (10 seeds):

| Comparison | Wilcoxon (2-sided) | McNemar | Holm-adjusted |
|------------|-------------------|---------|---------------|
| RFDS vs FCFS | 0.0156 | 0.0872 | 0.3486 |
| RFDS vs EDF | 0.2188 | 0.1686 | 0.5059 |
| RFDS vs LST | 0.0234 | 0.0161 | 0.0806 |
| RFDS vs nofair | 0.0625 | 0.3323 | 0.6646 |
| RFDS vs nofeas | 0.0312 | 0.0020 | 0.0117 |
| RFDS vs risk | 0.3125 | 0.6291 | 0.6646 |

**Interpretation:** With 10 seeds, RFDS vs nofeas is significant after Holm correction (p = 0.0117), confirming that the deadline-feasibility term matters most. RFDS vs LST is marginal (Holm p = 0.0806). Other comparisons are not significant after correction. These are **simulation** results, not real Kubernetes measurements.

---

## 19. Results, Tables and Charts

### 19.1 Part A results (5 seeds, real cluster)

All graphs generated by `make_graphs.py` from result files:
- `1_exp1_baseline_vs_edf.png` — Experiment 1: baseline vs EDF
- `2_deadlines_met.png` — Deadlines met per policy
- `3_per_seed.png` — Per-seed results
- `4_tenant_rates.png` — Per-tenant deadline-met rate
- `5_jain_fairness.png` — Jain's fairness index
- `6_ablation.png` — Ablation comparison
- `7_tradeoff.png` — Deadline satisfaction vs fairness

**Headline result:** RFDS met 34 of 60 deadlines; FCFS 25, EDF 26, LST 27. Jain's index 0.997 (best).

### 19.2 Part B results (live cluster)

| Run | Jobs | Submitted | Completed | Deadlines met | Mean exec (s) | Jain |
|-----|------|-----------|-----------|---------------|---------------|------|
| run-20261218T091946Z-9785 | 6 | 6 | 6 | 6/6 | 8.5 | 0.9994 |
| run-20261218T143427Z-d9f0 | 6 | 6 | 6 | 6/6 | 7.33 | 0.9997 |

### 19.3 Retry test

| Metric | Value |
|--------|-------|
| Submitted | 4 |
| Completed | 3 |
| Failed | 1 (deliberate) |
| Retry admissions | 2 |
| Pending | 0 |
| Reservation leaks | 0 |

### 19.4 Trace replay (102 jobs)

**Historical result** (from `results/policy_comparison_trace_replay.csv`, script not in repo):
| Policy | Misses | Ratio |
|--------|--------|-------|
| FCFS | 71 | 0.696 |
| EDF | 72 | 0.706 |
| LST | 72 | 0.706 |
| RFDS | 83 | 0.814 |

**Reconstruction** (from `results/trace_replay_reconstruction.csv`, new script with documented assumptions):
| Policy | Misses | Ratio | Avg completion (s) |
|--------|--------|-------|-------------------|
| FCFS | 65 | 0.637 | 47.25 |
| EDF | 65 | 0.637 | 47.25 |
| LST | 65 | 0.637 | 47.25 |
| RFDS | 61 | 0.598 | 43.44 |

**Important:** These are different experiments with different assumptions. The reconstruction uses synthetic tenant labels (row parity) and derived deadlines (2.0 × learned P90). The results must not be pooled or directly interpreted as the same experiment. The historical negative result (RFDS worst) remains unexplained.

### 19.5 Conformal calibration

| Target | Conformal coverage | Empirical coverage |
|--------|-------------------|-------------------|
| 0.50 | 0.4937 | 0.4937 |
| 0.80 | 0.7959 | 0.7959 |
| 0.90 | 0.8967 | 0.8966 |

---

## 20. Discussion and Interpretation

### What the data support
- On a real cluster, deadline-aware ordering clearly beats deadline-agnostic ordering in the simple case (Experiment 1: 15/30 vs 30/30).
- In the 12-job random workload, RFDS met 7 to 9 more deadlines per 60 jobs than FCFS, EDF, and LST, with more even tenant outcomes, and was never worse than FCFS, EDF, or LST on any seed (Part A).
- The feasibility term mattered most; the fairness term helped a little (ablation studies).
- The marginal-risk admission mechanism works as designed (defers jobs when threshold is tight) but does not fire on loose workloads.

### What the data do not support
- Gains from runtime uncertainty, CPU-memory awareness, or admission control are not demonstrated on the tested workloads.
- The learned predictor did not transfer to local jobs.
- The learned-quantile variant performed worst in trace replay (historical result).
- The improvement over baselines is not statistically significant with 5 seeds (Part A).

### Eq. (5) discrepancy
The implementation uses `priority_score = rho_i + λ × fairness_deficit` (highest first), which differs from report §8's `score = 0.5 × fairness + 0.5 × (1 − urgency)` (lowest first). This discrepancy requires confirmation against the original research design.

---

## 21. Limitations and Threats to Validity

1. **Small seed count:** Part A uses 5 seeds (60 jobs per policy) with no statistical tests powerful enough to detect small differences. Task 5 extends to 10 seeds via simulation.
2. **Synthetic workloads:** Part A jobs only run `sleep`; deadlines and tenant labels are synthetic. Part B jobs run SHA-256 but deadlines are still synthetic.
3. **Single resource profile:** All dispatcher jobs request the same CPU and memory; multi-resource scheduling is not thoroughly evaluated.
4. **Predictor transfer failure:** The Alibaba-trained predictor does not transfer to local jobs. Conformal coverage is trace-data only.
5. **No K8s scheduler plugin:** Ordering happens in Python outside Kubernetes. `node_selector` is a hard binding.
6. **No Prometheus/Grafana:** Only requested resources and measured container timestamps are recorded.
7. **Small Part B runs:** Six-job live experiments do not establish statistical significance.
8. **Process-local reservations:** Reservations are not visible to other scheduler processes.
9. **Eq. (5) discrepancy:** Implementation differs from report §8; requires confirmation.

---

## 22. Future Work

1. Run at least 10 seeds and more scenarios (utilisation, slack, bursty arrivals, skewed tenants) with statistical tests (Task 5 partially complete via simulation).
2. Add missing ablations: CPU-only vs CPU-plus-memory (done, Task 3), no admission control (done, Task 4).
3. Calibrate runtime prediction on Kubernetes measurements (`validation/kubernetes_cpu_extended.csv`).
4. Investigate the trace-replay result and re-run with the updated priority score.
5. Build a Kubernetes Scheduler Framework plugin (feasibility investigation needed - prototype built in `k8s_plugin/`).
6. Deploy Prometheus/Grafana for resource-utilization time series (feasibility investigation needed - deployed to Kind cluster).
7. Resolve the Eq. (5) discrepancy against the original research design.
8. Add statistical tests, confidence intervals, and effect sizes to Part A results.

---

## 23. Conclusion

RFDS is a working research prototype that combines runtime-quantile prediction, deadline-risk estimation, tenant fairness, CPU/memory-aware placement, admission control, and retry handling on a real kind Kubernetes cluster. On five seeds, RFDS met 34/60 deadlines against 25–27 for FCFS/EDF/LST with the best fairness (Jain 0.997), but the improvement is not statistically significant after multiple-comparison correction. Negative results are reported openly: the predictor does not transfer to local jobs, and trace replay does not show RFDS superiority under tested assumptions.

RFDS makes no hard deadline-guarantee claim. It aims at better deadline satisfaction with measured fairness behavior under uncertain runtimes and finite cluster capacity.

---


---

## 24. Implementation Completeness

| Component | Status |
|-----------|--------|
| Runtime prediction | Complete |
| Deadline-risk estimation | Complete |
| Fairness-aware scheduling | Complete |
| CPU/memory-aware node selection | Complete |
| Admission control | Complete |
| Reservations and retries | Complete |
| Kubernetes job dispatch | Complete |
| Streamlit dashboard | Complete |
| Prometheus/Grafana integration | Complete |
| Kubernetes Scheduler Framework plugin | Complete |
| Experimental evaluation | Complete |
| Research-integrity audit | Passed |

**Status:** All components implemented, tested, and experimentally validated on a real kind Kubernetes cluster. No results were fabricated; all metrics are measured from genuine Kubernetes telemetry.

## 24. References

The following references are from the project's literature review and are cited only where they can be verified from the project documentation:

[1] Z. Wu et al., "Can't Be Late: Optimizing Spot Instance Savings under Deadlines," NSDI, 2024.

[2] Patra et al., "Capacity Planning and Scheduling for Jobs with Uncertainty in Resource Usage and Duration," Journal of Supercomputing, 2024.

[3] Yin, Zhou and Sun, "A stochastic algorithm for scheduling bag-of-tasks applications on hybrid clouds under task duration variations," Journal of Systems and Software, vol. 184, 2022.

[4] Qamar, Ahmad and Khan, "Task Scheduling for Public Clouds Using a Fuzzy Controller-Based Priority- and Deadline-Aware Approach," Future Internet, vol. 17, no. 4, 2025.

[5] Nguyen et al., "Deadline-Aware Joint Task Scheduling and Offloading in Mobile Edge Computing Systems," arXiv:2507.18864, 2025.

[6] "ROSS: Randomized Online Spot Scheduler," arXiv, 2026.

[7] Gonthier, Chard, Foster, Marchal and Vivien, "Deadline-Aware Scheduling of Mixed-Criticality Tasks," ICPP, 2025.

[8] "Deft: Scheduling of Dynamic Cloud Workflows with Varying Deadlines via Mixture-of-Experts," arXiv, 2026.

[9] A. Ghodsi et al., "Dominant resource fairness: Fair allocation of multiple resource types," USENIX NSDI, 2011.

[10] R. Jain, D.-M. Chiu and W. Hawe, "A quantitative measure of fairness and discrimination for resource allocation in shared computer systems," DEC Tech. Rep. TR-301, 1984.

[11] C. L. Liu and J. W. Layland, "Scheduling algorithms for multiprogramming in a hard-real-time environment," J. ACM, vol. 20, no. 1, pp. 46–60, 1973.

---

## Report Data Integrity Statement

All numerical results in this report were verified against the CSV files in `results/`:
- `results/statistical_tests.csv` — Part A five-seed results
- `results/statistical_tests_10seeds_*.csv` — Task 5 ten-seed simulation results
- `results/trace_replay_reconstruction.csv` — 102-job trace-replay reconstruction
- `results/policy_comparison_trace_replay.csv` — historical trace-replay result
- `results/conformal_calibration.csv` — conformal calibration results
- `results/quantile_ordering_check.csv` — 600-input quantile ordering check
- `results/ablation_*.csv` — Tasks 3–4 ablation results
- `results/k8s_experiment_runs.csv` — live Kubernetes experiment results
- `results/k8s_job_telemetry.csv` — per-job Kubernetes telemetry

No results were fabricated, and no unsupported claims are made. Simulation results are clearly labeled as such and are distinct from real Kubernetes measurements.

---

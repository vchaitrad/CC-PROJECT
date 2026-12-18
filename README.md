# Risk-Aware and Fair Deadline-Constrained Scheduling of Multi-Tenant Batch Workloads in Kubernetes

Cloud Computing lab project, B.E. CSE (AI), KLE Technological University, Hubballi.
Author: Chaitra ([@vchaitrad](https://github.com/vchaitrad))

---

## Overview

The repository has two parts.

| Part | What it is | Status |
|---|---|---|
| A. Scheduling experiments | A Python dispatcher submits real Kubernetes Jobs and compares ordering policies | Run; results in section 6 |
| B. Extended prototype | Learned runtime quantiles, admission control, node capacity check, retry queue and a dashboard | Built, integrated and tested end-to-end on kind; see sections 7 and 12 |

RFDS in Part A and Part B are **different ordering rules**, so their results must not be mixed.

**Headline result (Part A):** RFDS met 34 of 60 deadlines; FCFS 25, EDF 26, LST 27.
**Also note:** in a separate trace-replay comparison RFDS did **worst** (section 7.3).

---

## 1. Aim

Implement, on a real Kubernetes cluster, a deadline-aware scheduling approach for competing batch jobs from multiple tenants, and compare it with FCFS, EDF and Least Slack Time (LST) on:

- deadline satisfaction (jobs finished by their deadline)
- tenant fairness (Jain's fairness index)

The approach is called **RFDS (Risk-Aware Fair Deadline Scheduler)**, taken from the team's research proposal dated 30 November 2026.

---

## 2. Problem

In a shared cluster, tenants submit jobs with different deadlines. Runtimes are uncertain and capacity is limited.

- The default behaviour (arrival order) ignores deadlines, so a short urgent job can wait behind long jobs and miss its deadline.
- Pure deadline ordering (EDF) fixes that but ignores tenants, so one tenant can keep being served first.

---

## 3. Research gaps (from the literature review)

The team reviewed eight papers (2020 to 2026). The gaps below are as reported in that review and still need to be rechecked against each paper's full limitations section before making novelty claims.

| Work | What it does | Gap to investigate |
|---|---|---|
| Wu et al. (2024), Can't Be Late | Spot + on-demand scheduling under deadlines | Assumes known runtime; mainly a single job |
| Patra et al. (2024), COSPiS | Plans batch start times from past duration and CPU usage | No fairness; CPU-focused; tight deadlines not tested |
| Yin, Zhou and Sun (2022) | Stochastic scheduling of bag-of-tasks on hybrid clouds | Metrics and limitations to confirm |
| Qamar, Ahmad and Khan (2025) | Fuzzy priority/deadline-aware cloud scheduling | Effect on lower-priority tasks |
| Nguyen et al. (2025) | Deadline-aware task scheduling and offloading | One-core, non-preemptive edge setting |
| ROSS (2026) | Randomized online spot scheduling | Single job with known length |
| Gonthier et al. (2025) | Online non-preemptive scheduling on identical processors | Heterogeneous resources; real-cluster validation |
| Deft (2026) | Deep RL for dynamic workflows with varying deadlines | Dependent workflows; training cost |

**Combined gap:** multiple competing jobs, uncertain runtimes, tight deadlines, more than one resource, and fairness between tenants, all together in a real Kubernetes setting.

---

## 4. Environment and setup

| Item | Details |
|---|---|
| Host | Ubuntu 64-bit VM on VMware Workstation (4 vCPU, 12 GB RAM) |
| Cluster | kind v0.33.0, node image `kindest/node v1.37.0`, kubectl 1.35.11 |
| Topology | 1 control-plane + 3 worker nodes |
| Node capacity | 1 CPU allocatable per node (kubelet `systemReserved`: cpu 3, memory 10Gi) |
| Job | `busybox:1.36` running `sleep`; each job requests 600m CPU and 256Mi memory |
| Concurrency | One job per worker at a time, so 3 jobs run in parallel |
| Languages | Bash, Python 3 |

Create the cluster:

```bash
kind create cluster --config cluster.yaml
kubectl get nodes
```

---

## 5. Procedure

### Experiment 1: Baseline vs EDF on the real cluster

1. Two tenants submit 6 Jobs: Tenant A has three 60 s jobs (deadline 200 s), Tenant B has three 20 s jobs (deadline 45 s).
2. **Baseline** submits A's jobs first. **EDF** submits the earliest-deadline jobs (B) first.
3. Time taken = job creation to completion. Each policy is run 5 times.

```bash
bash baseline.sh
bash edf.sh
```

### Experiment 2: Dispatcher with FCFS, EDF, LST and RFDS

A Python dispatcher keeps a queue of jobs and submits real Kubernetes Jobs through `kubectl`, never more than 3 at a time. The policy decides which queued job goes next. Every policy sees the same workload for a given seed.

| Parameter | Value |
|---|---|
| Jobs per run | 12, two tenants |
| Estimated runtime | 20, 30 or 40 s |
| Actual runtime | estimate x U(0.6, 1.6) |
| Inter-arrival gap | 3 to 9 s |
| Deadline | arrival + estimate x U(1.2, 2.5) (tight) |
| Seeds | 6, 7, 8, 9, 10 (60 jobs per policy) |

Policies:

| Policy | Ordering rule |
|---|---|
| FCFS | Arrival time |
| EDF | Earliest deadline |
| LST | Smallest slack = deadline - estimated runtime |
| **RFDS** | (1) jobs that can still meet their deadline first, (2) tenant with least service used so far, (3) earliest deadline |
| risk | RFDS with a pessimistic runtime (estimate x 80th-percentile multiplier) in the feasibility test |
| nofair | RFDS without the fairness term (ablation) |
| nofeas | RFDS without the deadline-feasibility term (ablation) |

Run:

```bash
for seed in 6 7 8 9 10; do for p in fcfs edf lst rfds; do python3 rfds.py $p $seed; done; done
for seed in 6 7 8 9 10; do for p in nofair nofeas; do python3 ablation.py $p $seed; done; done
for seed in 6 7 8 9 10; do python3 risk.py risk $seed; done
python3 summary.py
```

---

## 6. Results

### 6.1 Baseline vs EDF (real cluster, 5 runs)

| Policy | Tenant A (3 jobs) | Tenant B (3 jobs) | Deadlines met |
|---|---|---|---|
| Baseline (arrival order) | 62-71 s, all met | 84-93 s vs 45 s, all missed | **15 / 30** |
| EDF | 84-86 s, all met | 23-24 s vs 45 s, all met | **30 / 30** |

Ordering by deadline raised deadline satisfaction from 50% to 100%, and Tenant A still met its looser deadline.

### 6.2 FCFS vs EDF vs LST vs RFDS (5 seeds, 60 jobs each)

Jain's index is computed over the two tenants' deadline-met rates (1.0 = equal treatment).

| Policy | Met | Rate | Tenant A | Tenant B | Jain |
|---|---|---|---|---|---|
| FCFS | 25/60 | 0.42 | 0.36 | 0.47 | 0.982 |
| EDF | 26/60 | 0.43 | 0.36 | 0.50 | 0.973 |
| LST | 27/60 | 0.45 | 0.36 | 0.53 | 0.963 |
| **RFDS** | **34/60** | **0.57** | 0.54 | 0.59 | 0.997 |

### 6.3 Ablations and the uncertainty-aware variant

| Variant | Met | Rate | Tenant A | Tenant B | Jain | Change vs RFDS |
|---|---|---|---|---|---|---|
| RFDS (full) | 34/60 | 0.57 | 0.54 | 0.59 | 0.997 | |
| risk | 33/60 | 0.55 | 0.57 | 0.53 | 0.999 | -1 |
| nofair | 32/60 | 0.53 | 0.46 | 0.59 | 0.985 | -2 |
| nofeas | 30/60 | 0.50 | 0.46 | 0.53 | 0.995 | -4 |

### 6.4 Per-seed deadlines met (out of 12)

| Seed | FCFS | EDF | LST | RFDS | risk | nofair | nofeas |
|---|---|---|---|---|---|---|---|
| 6 | 5 | 5 | 5 | 7 | 6 | 7 | 6 |
| 7 | 6 | 6 | 6 | 6 | 6 | 6 | 7 |
| 8 | 7 | 8 | 9 | 10 | 8 | 8 | 9 |
| 9 | 3 | 4 | 4 | 5 | 6 | 5 | 5 |
| 10 | 4 | 3 | 3 | 6 | 7 | 6 | 3 |
| **Total** | 25 | 26 | 27 | **34** | 33 | 32 | 30 |

### 6.5 Findings

- RFDS met the most deadlines (34/60 vs 25 to 27 for the baselines). It was never worse than FCFS or EDF on any seed and tied on seed 7.
- The deadline-feasibility term mattered most: removing it cost 4 deadlines.
- The fairness term helped a little: removing it cost 2 deadlines, and Tenant A's rate fell from 0.54 to 0.46.
- FCFS, EDF and LST gave Tenant A 0.36 against 0.47 to 0.53 for Tenant B. RFDS was more even (0.54 and 0.59).
- Using runtime uncertainty gave no gain here (risk 33 vs RFDS 34).

---

### 6.6 Graphs (Part A)

All graphs are generated from the result files by `make_graphs.py`.

#### Experiment 1: Baseline vs EDF
![Experiment 1](1_exp1_baseline_vs_edf.png)

#### Deadlines met per policy
![Deadlines met](2_deadlines_met.png)

#### Per-seed results
![Per seed](3_per_seed.png)

#### Per-tenant deadline-met rate
![Tenant rates](4_tenant_rates.png)

#### Jain's fairness index
![Jain](5_jain_fairness.png)

The y-axis starts at 0.95, so the gaps look bigger than they are. All policies are between 0.963 and 0.999.

#### Ablation
![Ablation](6_ablation.png)

#### Deadline satisfaction vs fairness
![Trade-off](7_tradeoff.png)

---

## 7. Part B: extended prototype

### 7.1 Components

| File | What it does |
|---|---|
| `models/train_runtime_quantiles.py` | Trains P50, P80 and P90 gradient-boosting quantile models on a 200k-row sample (Alibaba batch trace) |
| `models/alibaba_quantile_predictor.py` | Loads the trained models and predicts runtime quantiles |
| `models/runtime_predictor.py` | Simple history-based median/P80/P90 estimator |
| `admission.py` | REJECT if P50 exceeds deadline slack; DEFER if resources are short; otherwise ADMIT with a risk label from P90 |
| `rfds_integrated.py` | Orders jobs by tenant dominant share, then slack, then applies admission |
| `rfds_node_capacity.py` | Checks free CPU and memory on each node |
| `rfds_k8s_dispatch.py`, `rfds_k8s_lifecycle.py`, `rfds_concurrent_dispatch.py`, `rfds_k8s_retry_dispatch.py` | Submit and track Jobs in the `rfds-validation` namespace |
| `rfds_demo.py` | Streamlit dashboard |

The risk label is reported but is not used to order jobs.

### 7.2 Runtime predictor (held-out test set, 39,936 rows)

| Quantile | Observed coverage | Pinball loss | Baseline pinball loss | Improvement | MAE (s) |
|---|---|---|---|---|---|
| P50 | 0.498 | 33.00 | 37.34 | 11.6% | 66.0 |
| P80 | 0.799 | 41.57 | 53.55 | 22.4% | 89.7 |
| P90 | 0.898 | 36.22 | 50.34 | 28.0% | 156.7 |

Coverage is close to the target on trace data. It **does not transfer to the local test jobs**: jobs that actually ran 10, 30 and 60 s all received the same prediction (P50 3.4 s, P90 19.3 s), because their input features were identical.

![Predictor](9_predictor.png)

### 7.3 Trace-replay comparison (102 jobs)

| Policy | Deadline misses | Miss ratio | Avg completion (s) | P90 completion (s) | Jain |
|---|---|---|---|---|---|
| FCFS | 71 | 0.696 | 40.8 | 81 | 0.997 |
| EDF | 72 | 0.706 | 28.9 | 87 | 0.997 |
| LST | 72 | 0.706 | 30.5 | 83 | 0.997 |
| RFDS | 83 | **0.814** | 29.3 | 82 | 0.997 |

RFDS missed the most deadlines here. The script that produced `results/policy_comparison_trace_replay.csv` is not in this repository, so the cause cannot yet be checked.

![Trace replay](8_trace_replay.png)

### 7.4 Kubernetes retry test

6 jobs submitted, 5 completed, 1 failed (a deliberately simulated failure), 4 admitted on retry, 0 left pending and 0 unreleased reservations. Log: `evidence/terminal/retry-test-results.txt`.

### 7.5 Run it

```bash
pip install numpy pandas scikit-learn joblib kubernetes streamlit matplotlib
kubectl create namespace rfds-validation
python3 rfds_k8s_retry_dispatch.py
python3 rfds_capacity_check.py
python3 rfds_fairness_check.py
streamlit run rfds_demo.py
```

Run from the repository root. If the `.joblib` models fail to load, use the scikit-learn version that trained them or retrain with `python3 models/train_runtime_quantiles.py`.

---

## 8. Limitations

- Part A uses 5 seeds (60 jobs per policy) with no statistical tests, so differences show a trend only.
- Workloads, deadlines and tenant labels are synthetic; Part A jobs only run `sleep`.
- All Part A jobs request the same CPU and memory, so multi-resource scheduling is not evaluated.
- The `risk` variant assumes the runtime distribution is known; it does not use the learned models.
- Part B predictions do not match local job runtimes (7.2), and RFDS was worst in trace replay (7.3).
- Ordering happens in Python outside Kubernetes. This is not a custom kube-scheduler plugin.

## 9. Future work

- Calibrate the runtime predictor on Kubernetes measurements (`validation/kubernetes_cpu_extended.csv`)
- Investigate the trace-replay result and add its script
- Ablation of admission control; CPU-only vs CPU + memory
- Waiting time, utilisation and overhead metrics; more seeds and statistical tests; COSPiS comparison
- A Kubernetes scheduler plugin

---

## 10. Repository contents

| File | Purpose |
|---|---|
| `cluster.yaml` | kind cluster config (1 control-plane + 3 workers) |
| `baseline.sh`, `edf.sh`, `results.txt` | Experiment 1 scripts and 5-run results |
| `dispatch.py`, `hard.py` | Dispatcher with FCFS/EDF/LST; hard workload variant |
| `rfds.py`, `make_rfds.py` | RFDS policy and the script that generates it |
| `ablation.py`, `make_ablation.py` | nofair and nofeas ablations |
| `risk.py`, `make_risk.py` | Risk-aware variant |
| `hard_results.txt`, `rfds_results.txt`, `ablation_results.txt`, `risk_results.txt` | Raw run logs |
| `summary.py`, `summary.txt` | Computes deadlines met, per-tenant rates and Jain's index |
| `make_graphs.py`, `1_...png` to `7_...png` | Generates and stores the 7 result graphs |
| `admission.py`, `rfds_*.py`, `models/` | Part B (section 7) |
| `data/` | 200k-row runtime sample |
| `validation/`, `results/` | Model evaluation, calibration measurements and policy comparisons |
| `evidence/terminal/` | Screenshots and logs |

---

## 11. Screenshots

### Project structure
![Project structure](evidence/terminal/01-project-structure.png)

### Model validation
![Model validation](evidence/terminal/02-model-validation.png)

### Experiment results
![Experiment results](evidence/terminal/03-experiment-results.png)

### Kubernetes status
![Kubernetes status](evidence/terminal/04-kubernetes-status.png)

### Retry results
![Retry results](evidence/terminal/05-retry-results.png)

---

## 12. Implementation completion (18 December 2026)

A follow-up pass completed the Part B integration on a real kind cluster.
`IMPLEMENTATION.md` gives the equation-by-equation verification; the short
version is below.

| Item | What changed |
|---|---|
| Equations | Eq (3) rho and Eq (4) sigma are now computed from per-node start delays and reach admission; Eq (5) `rho + lambda * deficit` now orders the concurrent dispatcher's pending queue; Eq (6) still selects the minimum-residual node. |
| Reservations | Job-scoped, idempotent reservations under a lock; atomic node reservation before Job creation; no tenant-total overcommit or duplicate release. |
| Lifecycle | Fairness accounting starts at Running and stops at terminal; reservations release on confirmed terminal state or confirmed deletion, including interrupt and timeout paths. |
| Inputs | Required fields, non-negative finite resources, positive deadlines/capacities and start delays are validated. |
| Telemetry | Real PodScheduled delay, container execution time, Eq values, fairness time series and retry events are written to `results/` and `validation/` CSV files. Ablation mode (`cpu_only`, `marginal_risk`, `no_admission`, `default`) is recorded per job. |
| Ablation flags | `--cpu-only` (Eq(6) uses CPU residual only), `--no-admission` (bypass scheduler.schedule()), `--marginal-risk-threshold` (DEFER when marginal risk exceeds threshold). Default behaviour unchanged when flags are absent. |
| Dashboard | The submission form now uses Eq (3)-(6) and submits a node-bound Job; reservation leaks on failed submission are fixed; three tabs display actual result files. |
| Tests | 12 new unit tests (`tests/test_rfds.py`) plus the earlier fairness/capacity/retry scripts; all pass. |
| Statistics | `validation/statistical_tests.py` reproduces Part A statistics from raw logs. |
| Reproducibility | `bash run_demo.sh` runs prerequisites, tests, model checks, a 6-job live experiment and retry validation without deleting existing data. |

Observed in the reproducible demo (`run-20261218T091946Z-9785`): 6/6
deadlines met, mean measured start delay 0.167 s, mean measured execution
8.5 s, final weighted Jain index 0.9994; no reservation leaks. The retry run
`retry-20261218T092037Z-e226` submitted 4 Jobs, completed 3, failed 1 on
purpose and admitted 2 on retry with nothing left pending. These are small,
synthetic runs and are not evidence of statistical significance.

Four items were then implemented in small tested stages (see
`IMPLEMENTATION.md` section 7):

* **102-job trace replay** — `validation/trace_replay.py` is a new,
  documented reconstruction using the 102 measured calibration jobs. Under
  its stated synthetic deadlines/tenants it gives RFDS 61 misses vs 65 for
  FCFS/EDF/LST. It does **not** reproduce the historical CSV (RFDS 83
  misses); both results are retained and must not be pooled.
* **Conformal calibration** — split-conformal Eq(4) bounds with finite-sample
  correction; held-out trace coverage 0.4937 / 0.7959 / 0.8967 for targets
  0.50 / 0.80 / 0.90. Valid on trace data only.
* **Marginal-risk admission** — DEFER when the extra miss probability
  imposed on admitted jobs exceeds a threshold. On a tight workload, a
  0.0002 threshold deferred 4 of 6 jobs (2 submitted, 2 met); a 0.1
  threshold never fired. This demonstrates the mechanism and its cost, not
  an improvement.
* **Ablation experiments** — `validation/run_ablation_cpu_mem.py` compares
  CPU-only vs CPU-plus-memory Eq.(6) placement; `validation/run_ablation_admission.py`
  compares default vs marginal-risk vs no-admission admission control. Both
  use identical workloads and seeds. On the tested loose 6-job workload,
  all variants met 6/6 deadlines with DSR 1.0 and Jain 1.0 — differences
  only appear under tight capacity/deadline conditions.
* **Monitoring** — `monitoring/deploy_monitoring.sh` deploys Prometheus and
  Grafana to the Kind cluster; `validation/prometheus_metrics.py` exposes
  RFDS scheduling metrics (jobs submitted/completed/failed/deferred/rejected,
  deadline hits/misses, scheduling latency, execution time, reservation CPU/memory).
  The dispatcher exposes metrics via `--metrics-port`. Prometheus is configured
  to scrape the dispatcher at `rfds-dispatcher.monitoring.svc.cluster.local:9091`.
  Note: Kind cluster pods cannot reach the WSL2 host directly, so end-to-end
  scraping requires the dispatcher to run as an in-cluster pod.

The full suite is now 28 unit tests plus the older checks, all passing.
Still open: the original trace-replay script, local predictor calibration
(Task 6), and the predictor's failure to transfer to local jobs.
`IMPLEMENTATION.md` section 10 contains the prioritized plan with files,
stages and honest status labels. No hard deadline guarantee is claimed.

**Eq. (5) implementation note:** the concurrent dispatcher ranks jobs with
`priority_score = rho_i + lambda * fairness_deficit_u` (highest score first),
where `rho_i` is the empirical Eq.(3) miss probability and `fairness_deficit_u`
is the normalized target-minus-actual service share. This differs from the
priority formula stated in report §8
(`urgency = min(1, P90/slack)`; `score = 0.5 × fairness + 0.5 × (1 − urgency)`;
lowest score first). The implementation was **not** changed to match report
§8 because the original research design does not unambiguously specify which
formula is intended. The discrepancy requires confirmation against the
research design before either formula is adopted as authoritative. No claim
is made that the implementation is equivalent to the report formula.

---

## References

1. Wu et al., "Can't Be Late: Optimizing Spot Instance Savings under Deadlines," NSDI 2024.
2. Patra et al., "Capacity Planning and Scheduling for Jobs with Uncertainty in Resource Usage and Duration," Journal of Supercomputing, 2024.
3. Yin, Zhou and Sun, "A stochastic algorithm for scheduling bag-of-tasks applications on hybrid clouds under task duration variations," JSS 184, 2022.
4. Qamar, Ahmad and Khan, "Task Scheduling for Public Clouds Using a Fuzzy Controller-Based Priority- and Deadline-Aware Approach," Future Internet 17(4), 2025.
5. Nguyen et al., "Deadline-Aware Joint Task Scheduling and Offloading in Mobile Edge Computing Systems," arXiv, 2025.
6. "ROSS: Randomized Online Spot Scheduler," arXiv, 2026.
7. Gonthier, Chard, Foster, Marchal and Vivien, "Deadline-Aware Scheduling of Mixed-Criticality Tasks," ICPP 2025.
8. "Deft: Scheduling of Dynamic Cloud Workflows with Varying Deadlines via Mixture-of-Experts," arXiv, 2026.

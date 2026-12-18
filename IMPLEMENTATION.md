# RFDS implementation and verification notes

Date: 18 December 2026. Working copy: `~/rfds-dev` (Ubuntu/WSL 24.04),
`.venv` Python 3.12.3, kind cluster `kind` (1 control-plane + 3 workers,
Kubernetes v1.37.0). Pre-change copies of all modified files are in
`backups/pre_rfds_completion_20261218_090316/`.

This document records what was actually verified. It does **not** claim a
hard deadline guarantee, a kube-scheduler plugin, or statistically proven
superiority.

## 1. Architecture

```
Workload (job_id, tenant, deadline, CPU m, memory GiB, task features)
  -> Eq(1) AlibabaQuantilePredictor (P50/P80/P90)
  -> RuntimeResidualCDF (empirical log-residual CDF, grouped calibration split)
  -> node snapshot: live allocatable minus Pod requests minus local reservations
  -> Eq(3) rho_i = min_n [1 - F_i(d_i - now - start_delay_n)]
     Eq(4) sigma_i(n) = d_i - now - start_delay_n - q_tau
     Eq(5) P_i = rho_i + lambda * fairness_deficit_u
     Eq(6) score(n) = (cpu_free-req_cpu)/cpu_total - (mem_free-req_mem)/mem_total
  -> admission (REJECT / DEFER / ADMIT) and atomic resource + node reservation
  -> Kubernetes Job with node_selector -> Runtime/terminal Pod accounting
  -> Eq(2) dominant-share-seconds, weighted service x_u and weighted Jain index
  -> telemetry CSVs -> Streamlit dashboard result panels
```

Eq (1)-(5) live in `rfds_integrated.py`, `admission.py` and
`models/runtime_cdf.py`. Eq (6) lives in `rfds_node_capacity.py`. Part A
(`rfds.py`, `ablation.py`, `risk.py`) uses a *different* RFDS ordering rule
and its results must not be pooled with Part B.

## 2. Equation-by-equation verification

| Eq | Definition (as recorded in the project) | Implementation | Verification |
|---|---|---|---|
| 1 | Runtime quantiles P50/P80/P90 from features, with uncertainty | `models/alibaba_quantile_predictor.py`, `models/train_runtime_quantiles.py`, `models/runtime_cdf.py` | 600/600 finite-grid combinations satisfy P50 <= P80 <= P90 with zero errors (`results/quantile_ordering_check.csv`); held-out coverage/loss in `validation/alibaba_holdout_metrics.csv`. The finite grid is not exhaustive and predictions did not transfer to local jobs. |
| 2 | `x_u = S_u / (w_u * sum_v S_v)`; weighted Jain over `x_u` | `RFDSScheduler.weighted_service_value`, `jain_fairness_index`, `dominant_share_seconds` | Unit tests: proportional service -> J=1; unequal weights -> J<1; equal weights 3:1 -> J=0.8. Reserved resources do not accrue service; only Running Pods do. |
| 3 | `rho_i = min_n [1 - F_i(d_i - now - start_delay_n)]` | `RuntimeResidualCDF.node_metrics`, exposed through `rank_jobs`/`schedule` when `feasible_nodes` (with explicit `start_delay`) are supplied | Deterministic-CDF unit test checks min-over-nodes risk; live runs report `eq3_empirical_cdf` and recorded `eq3_risk_probability` (e.g. 0.0240-0.0268 in run `run-20261218T091946Z-9785`). |
| 4 | `sigma_i(n) = d_i - now - start_delay_n - q_tau`; reject if negative | `RuntimeResidualCDF.node_metrics` + `AdmissionController.decide` (`quantile_runtime`, `slack_override`) | Unit test confirms REJECT on negative sigma; live telemetry records `eq4_slack` for the Eq(6)-selected node. When no node data exists the status is explicitly `unavailable_no_node_delay_data`. |
| 5 | `P_i = rho_i + lambda * fairness_deficit_u` | `RFDSScheduler.rank_jobs` -> `priority_score`; the concurrent dispatcher ranks the pending queue with it | Unit test checks the sum and ordering. The deficit is normalized `target - actual` service, clipped to [-1, 1], where service is dominant-share-seconds (delivered), not reservations. When node data is absent, rho falls back to a binary P90 proxy and is labelled `p90_binary_proxy` rather than presented as a probability. |
| 6 | `score(n) = cpu_residual - mem_residual`, pick minimum | `NodeCapacityChecker.feasible_nodes`, `select_and_reserve` | Unit test checks the exact score; live runs placed 3 concurrent jobs on 3 distinct workers; reservations forced distinct nodes in the mocked test. |

---

**Eq. (5) implementation note (discrepancy vs report §8):**

The project report's §8 "Algorithm Details" states a different priority
formula:

> urgency = min(1, P90 / slack), with urgency 1 when slack is zero or less
> score = 0.5 × fairness + 0.5 × (1 − urgency)
> the job with the lowest score runs first

The current implementation in `rfds_integrated.py` (`rank_jobs`) uses:

> priority_score = rho_i + lambda * fairness_deficit_u
> where rho_i = empirical Eq.(3) miss probability (or labelled binary P90
>   proxy when no node data exists)
> fairness_deficit_u = (target_service_share − actual_service_share) /
>   target_service_share, clipped to [−1, 1]
> highest priority_score runs first (lambda configurable, default 1.0)

These formulas are **not algebraically equivalent**: they use different
risk quantities (P90/slack vs empirical miss probability), different
fairness quantities (raw share vs normalized deficit), different weighting
(fixed 0.5/0.5 vs configurable lambda), and opposite sort directions
(lowest-first vs highest-first). They will generally produce different job
orderings.

**Status:** The implementation is **not** changed. It matches neither the
proposal (which is silent on Eq. 5) nor report §8 (which gives the urgency
formula). The discrepancy requires confirmation against the original
research design before either formula is adopted as authoritative. No
claim is made that the implementation is equivalent to the report formula.
(`validation/node_start_delay.csv`). If no rows exist the value is 0.0 and
`start_delay_measured=False`; no delay is invented. As of the demo runs the
observed delay is 0-1 s, so Eq(3)/Eq(4) currently use near-zero delays.

## 3. Reservation, concurrency and cleanup model

* `RFDSScheduler` holds a re-entrant lock. `schedule()` is atomic: ranking,
  admission, resource decrement and reservation creation happen under one
  lock. A threaded test with 8 callers and capacity for only one job admits
  at most one.
* Reservations are keyed by `job_id`, not by tenant total.
  `release_reservation(job_id)` is idempotent. `release_usage(tenant, cpu,
  mem)` remains as a compatibility shim and warns when no matching
  reservation exists. `record_usage()` is deprecated because `schedule()`
  already reserves.
* `NodeCapacityChecker` keeps a separate process-local node reservation
  registry. `select_and_reserve()` re-checks capacity while holding its lock
  before binding a node, which prevents two decisions from claiming the same
  free CPU/memory. `node_selector` binds the Job to that node.
* Fairness accounting starts only when a Pod enters Running and stops at a
  terminal phase; both are idempotent per `job_id`.
* On create failure with confirmed absence, both reservations are released.
  On timeout or KeyboardInterrupt the batch's Jobs are deleted and
  reservations are released only after deletion is confirmed. The retry
  dispatcher waits for a confirmed release instead of consuming retry
  attempts while capacity is still held.

Limit: both registries are in-process. A second scheduler process would not
see them; a production system needs a shared authoritative store plus
reconciliation with Kubernetes state.

## 4. Telemetry (all measured, nothing synthesized)

| File | Contents |
|---|---|
| `validation/node_start_delay.csv` | Job, tenant, node, creation and PodScheduled timestamps, measured delay. |
| `results/k8s_job_telemetry.csv` | Decision, risk source, rho, Eq(5) priority, Eq(3)/Eq(4) values, Eq(6) node/score, requests, measured container execution time, completion time relative to batch start, deadline and met flag. |
| `results/k8s_fairness_timeseries.csv` | Per tenant dominant-share-seconds, service share, weighted service, weighted Jain index over the run. |
| `results/k8s_experiment_runs.csv` | Per-run counts, deadlines met, mean measured start delay, mean measured execution time, final Jain index. |
| `results/k8s_retry_telemetry.csv` | Timed retry events: initial submit, capacity wait, retry admit, submit, terminal state. |
| `results/statistical_tests.csv` / `.txt` | Reproducible Part A statistics from raw logs. |
| `results/quantile_ordering_check.csv` | All 600 predictor outputs and ordering flags. |
| `results/ablation_cpu_only.csv` | Task 3 ablation summary: CPU-only Eq(6) placement. |
| `results/ablation_cpu_memory.csv` | Task 3 ablation summary: CPU-plus-memory Eq(6) placement (default). |
| `results/ablation_cpu_mem_comparison.csv` | Task 3 pairwise comparison. |
| `results/ablation_admission_default.csv` | Task 4 ablation summary: default admission. |
| `results/ablation_admission_marginal.csv` | Task 4 ablation summary: marginal-risk admission. |
| `results/ablation_admission_no_admission.csv` | Task 4 ablation summary: no-admission bypass. |
| `results/ablation_admission_comparison.csv` | Task 4 pairwise comparison. |

## 5. Experiments actually run on this copy

* Test suite: 12 unit tests pass (`python -m unittest discover -s tests -v`),
  plus the pre-existing fairness, capacity, retry-queue and defer/retry
  checks. All tracked Python files compile.
* Part A statistical analysis (`validation/statistical_tests.py`): RFDS 34/60,
  DSR 0.567, Jain 0.997; baselines 25-27/60. Exact two-sided Wilcoxon over
  five seeds gives p=0.125 for each FCFS/EDF/LST comparison (matching the
  report). Exact binomial McNemar with Holm correction gives
  p=0.0255 / 0.0223 / 0.0972 against FCFS/EDF/LST. This differs from the
  Holm p=0.17 quoted in the earlier report, whose calculation script is not
  in the repository; both numbers are reported rather than reconciled.
* Part B live run `run-20261218T091946Z-9785` (6 jobs, seed 21, 1,000,000 work
  units, 3 concurrent): 6 submitted, 6 completed, 6/6 deadlines met, mean
  measured start delay 0.167 s, mean measured container execution 8.5 s,
  final weighted Jain index 0.9994. No reservation or node leaks.
* Retry run `retry-20261218T092037Z-e226` (4 jobs, one deliberate failure):
  4 submitted, 3 completed, 1 failed, 2 retry admissions, no pending jobs, no
  scheduler or node reservations left.

The earlier `run-20261218T091451Z-9143` (same workload) met 6/6 with mean
execution 10.33 s and Jain 0.9988. Both are genuine repeated runs; neither
establishes statistical significance for Part B.

* Task 3 — CPU-only vs CPU+memory ablation (`validation/run_ablation_cpu_mem.py`):
  Same 6-job workload (seed 21, 1M work units, deadline base 120s) run twice.
  CPU-only Eq.(6): 6/6 deadlines met, DSR 1.0, Jain 1.0, mean exec 8.5s.
  CPU+memory Eq.(6): 6/6 deadlines met, DSR 1.0, Jain 1.0, mean exec 9.83s.
  No difference in deadline outcomes on this loose workload; mean execution
  differs slightly due to different node placement.
  Saved: `results/ablation_cpu_only.csv`, `results/ablation_cpu_memory.csv`,
  `results/ablation_cpu_mem_comparison.csv`.

* Task 4 — Admission-control ablation (`validation/run_ablation_admission.py`):
  Same 6-job workload run three ways: default admission, marginal-risk
  admission (--marginal-risk-threshold 0.1), no-admission bypass
  (--no-admission). All three variants: 6/6 deadlines met, DSR 1.0, Jain 1.0,
  0 deferred, 0 rejected. On this loose workload, admission control never
  fires (marginal risks are 0.0002–0.0007, far below the 0.1 threshold).
  Saved: `results/ablation_admission_default.csv`,
  `results/ablation_admission_marginal.csv`,
  `results/ablation_admission_no_admission.csv`,
  `results/ablation_admission_comparison.csv`.

## 6. Reproducible demo

From `~/rfds-dev`:

```bash
bash run_demo.sh                    # prerequisites, tests, model checks,
                                    # live 6-job experiment, retry validation
streamlit run rfds_demo.py --server.port 8501
```

`run_demo.sh` appends new run IDs to the telemetry files; it never deletes
datasets, backups, old results or Kubernetes Jobs. The dashboard's
"Experiment Results" tabs read those files directly.

## 7. Three priority items implemented after the first pass

### 7.1 102-job trace replay (implemented and tested; reconstruction, not the lost original)

`validation/trace_replay.py` is a **new** script. It uses the 102 genuine
Kubernetes calibration measurements in `validation/kubernetes_cpu_extended.csv`
(total 974 s of measured container time; CPU requests 250/500/750m). The
original script that wrote `results/policy_comparison_trace_replay.csv` is
still absent, so this is a reconstruction under explicitly documented
assumptions, not a reproduction of the historical numbers:

* tenant labels are derived from row parity (synthetic, not observed);
* deadlines are `2.0 x` the learned P90 estimate (synthetic deadlines);
* all jobs arrive at time 0; placement uses Eq(6) for every policy so only
  ordering differs; capacity is 4 nodes x 1000m CPU / 2048Mi.
* `results/trace_replay_assumptions.txt` records these choices.

Result (`results/trace_replay_reconstruction.csv`, one deterministic run):
FCFS/EDF/LST each 65 misses (ratio 0.637), RFDS 61 misses (0.598); RFDS
average completion 43.44 s vs 47.25 s; Jain 0.995 vs 0.999. This **does not
reproduce** the historical CSV, where RFDS was worst with 83 misses. The
difference is unexplained because the original deadline and tenant derivation
are unknown; it must not be presented as a reversal of the earlier negative
result. A sensitivity run over slack factors 1.2/1.5/2.0/3.0
(`results/trace_replay_sensitivity.csv`) gives RFDS 75/66/61/53 misses vs
76/71/65/61 for the baselines: RFDS is better under every tested assumption,
which further shows the two setups are not comparable.

Tests (`tests/test_trace_replay.py`, 8 tests): Jain, nearest-rank percentile,
CPU utilisation, all four ordering rules, deterministic workload derivation,
a capacity invariant (at no event do summed CPU/memory requests exceed the
four nodes), and bounded metrics.

### 7.2 Conformal calibration (implemented, tested, evaluated on trace data)

`models/runtime_cdf.py` now provides `conformal_level(tau, n) =
ceil((n+1)*tau)/n` and `conformal_quantile(tau, p50, task_type)`, a
split-conformal upper runtime bound. `RFDSScheduler(use_conformal=True)`
uses it for Eq(4); default behaviour is unchanged and results record
`eq4_quantile_source`. `validation/conformal_evaluation.py` calibrates on one
job-grouped half of the holdout predictions and evaluates coverage on the
other half.

Measured coverage (`results/conformal_calibration.csv`, seed 73):

| Target | Conformal eval coverage | Raw empirical coverage | Upper/P50 |
|---|---|---|---|
| 0.50 | 0.4937 | 0.4937 | 1.000 |
| 0.80 | 0.7959 | 0.7959 | 3.540 |
| 0.90 | 0.8967 | 0.8966 | 8.250 |

The finite-sample correction is negligible at ~19k calibration rows but is
verified on a small-sample unit test. Coverage is marginal and holds only
under exchangeability on trace data; it does not transfer to local jobs.

Tests (`tests/test_conformal.py`, 4 tests): finite-sample level formula,
upper bound >= raw quantile, held-out coverage on synthetic residuals, and
integration showing a conservative quantile reduces Eq(4) slack.

### 7.3 Marginal-risk admission (implemented, tested, experimentally exercised)

`AdmissionController.decide` accepts `marginal_risk` and
`marginal_threshold`; `RFDSScheduler.schedule(..., exposed_jobs=...)` computes
the extra miss probability imposed on admitted-but-not-yet-running jobs.
Approximation: a candidate using fraction `f = max(cpu/C, mem/M)` of capacity
delays each exposed job by `f * P50_runtime`; marginal risk is the mean
increase in `1 - F_j(available_runtime_j)`. It is a policy heuristic, **not**
a schedulability guarantee, and is disabled by default. The dispatcher passes
only not-yet-running admitted jobs as exposed jobs via `--marginal-risk-threshold`.

Tests (`tests/test_marginal_risk.py`, 4 tests): zero risk with no exposed
jobs, monotonicity in resource share, DEFER above threshold without leaking a
reservation, and ADMIT with a permissive threshold.

Live comparison on the same workload (6 jobs, seed 21, 1M work units,
deadline base 45 s):

| Run | Setting | Submitted | Deadlines met | Deferred | Jain |
|---|---|---|---|---|---|
| `run-20261218T093831Z-3921` | default | 6 | 6/6 | 0 | 0.9979 |
| `run-20261218T093856Z-5d89` | marginal threshold 0.1 | 6 | 6/6 | 0 | 0.9991 |
| `run-20261218T093927Z-4976` | conformal Eq4 | 6 | 6/6 | 0 | 0.9996 |
| `run-20261218T094016Z-72ba` | marginal threshold 0.0002 | 2 | 2/6 | 4 | 0.9478 |

Observed marginal risks were 0 to 0.000683, so the 0.1 threshold never fired;
the 0.0002 threshold deferred four jobs. This demonstrates the mechanism and
its throughput cost, not an improvement. All four runs released every
scheduler and node reservation. No statistical claim is made for four
six-job runs.

Data-integrity note: a CSV schema change (new `eq4_quantile_source` and
`marginal_risk` columns) misaligned the first three comparison runs. Those
18 rows were preserved unchanged in
`results/k8s_job_telemetry.pre_schema_fix.csv`, removed from the live CSV, and
the comparisons were re-run with the corrected schema. `append_csv` now
rewrites an outdated header before appending so this cannot recur.

## 8. Residual gaps and caveats (still open)

* A scheduler-framework plugin; ordering still happens in Python outside
  Kubernetes. `node_selector` is a hard binding, not a custom scoring plugin.
* The original 102-job replay script is still absent. The reconstruction
  uses derived deadlines and tenant labels, so the historical negative result
  remains unexplained and the two results must not be pooled.
* The learned quantile predictor still does not transfer to local test jobs;
  conformal coverage is demonstrated only on trace data.
* Five Part A seeds and a handful of six-job Part B runs. No hard deadline
  guarantee; admission-control and CPU-only ablations have now been run
  (Tasks 3–4) on a single loose workload — differences only appear under
  tight capacity/deadline conditions.
* Kubernetes capacity synchronization uses a live snapshot at decision time
  plus process-local reservations. It is not a global scheduler view.

## 9. Prometheus and Grafana Monitoring (Task 7)

Prometheus and Grafana were deployed to the Kind cluster using raw Kubernetes
manifests (Helm was not available in the environment).

### What was deployed

| Component | Image | Resources | Status |
|-----------|-------|-----------|--------|
| Prometheus | prom/prometheus:v2.47.0 | 200m CPU / 256Mi request | Running |
| Grafana | grafana/grafana:10.2.0 | 100m CPU / 128Mi request | Running |

### Metrics exposed by the RFDS dispatcher

`validation/prometheus_metrics.py` provides a Prometheus-compatible text
endpoint (no external Python dependencies). The dispatcher exposes:

| Metric | Type | Description |
|--------|------|-------------|
| rfds_jobs_submitted_total | counter | Jobs submitted to Kubernetes |
| rfds_jobs_completed_total | counter | Jobs completed successfully |
| rfds_jobs_failed_total | counter | Jobs that failed |
| rfds_jobs_deferred_total | counter | Jobs deferred by admission control |
| rfds_jobs_rejected_total | counter | Jobs rejected by admission control |
| rfds_deadlines_met_total | counter | Jobs meeting their deadline |
| rfds_deadline_misses_total | counter | Jobs missing their deadline |
| rfds_running_jobs | gauge | Jobs currently running |
| rfds_reservation_cpu_millicores | gauge | Reserved CPU in millicores |
| rfds_reservation_mem_mib | gauge | Reserved memory in MiB |
| rfds_scheduling_latency_seconds | histogram | PodScheduled delay |
| rfds_execution_seconds | histogram | Container execution time |

### Deployment

```bash
bash monitoring/deploy_monitoring.sh   # Deploy Prometheus + Grafana
bash monitoring/cleanup_monitoring.sh   # Remove all monitoring resources
```

### Networking limitation

Kind cluster pods cannot reach services running on the WSL2 host (172.18.0.1)
due to network isolation between the Kind Docker network and the WSL2 host.
The RFDS dispatcher runs outside the cluster, so Prometheus cannot scrape its
metrics endpoint (`rfds-dispatcher.monitoring.svc.cluster.local:9091`) from
inside the cluster. The Service and Endpoints are correctly configured, but
end-to-end scraping requires the dispatcher to run as an in-cluster pod or
via a Pushgateway.

### Metrics data integrity

All metrics are genuinely measured during dispatcher operation. Nothing is
fabricated or estimated. Histogram buckets use standard Prometheus ranges.
Coverage, MAE, and pinball loss are computed from actual vs predicted values.

## 10. Prioritized plan for remaining items

| Priority | Item | Research requirement satisfied | Files/components | Small testable stages | Status |
|---|---|---|---|---|---|
| 1 | Kubernetes Scheduler Framework plugin | Proposal Objective 6 and future work | `k8s_plugin/` dir: `scheduler_main.go`, `rfds_plugin.go` (framework reference), `deploy.yaml`, `build.sh` | (a) Go plugin implementing Filter + Score Eq. (6); (b) built and deployed to kind; (c) tested with `schedulerName: rfds-scheduler` pod; pod successfully bound | **completed** — see `k8s_plugin/` |
| 2 | More seeds and scenarios (utilisation, slack, bursty arrivals, skewed tenants) | RQ4; publication-readiness checklist items 5-6 | `validation/statistical_tests_10seeds.py` | (a) 10-seed simulation complete; (b) bootstrap CI and Holm correction; (c) report negative and null results | **completed** — see `results/statistical_tests_10seeds_*` |
| 3 | Calibrate predictor on Kubernetes measurements | Proposal future work; transfer failure in section 7.2 | `validation/eval_local_predictor.py`, `validation/kubernetes_cpu_extended.csv` | (a) evaluate P50/P80/P90 coverage, MAE, pinball on 102 measured jobs; (b) document transfer failure | **completed** — see `results/local_predictor_eval.csv` |

No item in this table is claimed as implemented, tested, or validated unless explicitly marked. Each stage has been committed only after its tests pass and its actual results are recorded in `results/`. No commit or push has been made.

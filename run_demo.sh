#!/usr/bin/env bash
# Reproducible RFDS demonstration.  Run from ~/rfds-dev in WSL.
# Does not delete datasets, backups, previous results, or Kubernetes Jobs.
set -euo pipefail

cd "$(dirname "$0")"
PY=".venv/bin/python"

echo "===== 0. PREREQUISITES ====="
test -x "$PY" || { echo "Missing .venv Python"; exit 1; }
"$PY" --version
KUBECTL="$(command -v kubectl 2>/dev/null || command -v kubectl.exe 2>/dev/null || true)"
test -n "$KUBECTL" || {
  echo "kubectl (or kubectl.exe) is required for the kind cluster"; exit 1;
}
"$KUBECTL" get nodes >/dev/null
"$KUBECTL" get namespace rfds-validation >/dev/null 2>&1 || \
  "$KUBECTL" create namespace rfds-validation

echo "===== 1. SYNTAX AND TESTS ====="
fail=0
while IFS= read -r f; do
  "$PY" -m py_compile "$f" || fail=1
done < <(find . -name '*.py' -not -path './.venv/*' -not -path './backups/*')
test "$fail" -eq 0
"$PY" -m unittest discover -s tests -v
"$PY" rfds_fairness_check.py
"$PY" rfds_capacity_check.py

echo "===== 2. MODEL CHECKS ====="
"$PY" validation/check_quantile_ordering.py
"$PY" models/alibaba_quantile_predictor.py
"$PY" validation/statistical_tests.py
"$PY" validation/trace_replay.py
"$PY" validation/trace_replay.py --sensitivity
"$PY" validation/conformal_evaluation.py

echo "===== 3. LIVE KUBERNETES EXPERIMENT (6 jobs) ====="
"$PY" rfds_concurrent_dispatch.py \
  --jobs 6 --seed 21 --work-units 1000000 --deadline-base 120

echo "===== 4. RETRY / CLEANUP VALIDATION ====="
"$PY" rfds_k8s_retry_dispatch.py \
  --jobs 4 --seed 12 --work-units 100000 --max-retries 1

echo "===== 5. DASHBOARD ====="
echo "Start the dashboard with:"
echo "  streamlit run rfds_demo.py --server.port 8501"
echo
echo "Generated data:"
echo "  validation/node_start_delay.csv"
echo "  results/k8s_job_telemetry.csv"
echo "  results/k8s_fairness_timeseries.csv"
echo "  results/k8s_experiment_runs.csv"
echo "  results/k8s_retry_telemetry.csv"
echo "  results/statistical_tests.csv / .txt"
echo "  results/quantile_ordering_check.csv"
echo "  results/trace_replay_reconstruction.csv / _sensitivity.csv"
echo "  results/conformal_calibration.csv"

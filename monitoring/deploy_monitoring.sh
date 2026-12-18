#!/usr/bin/env bash
# Deploy Prometheus and Grafana to the local Kind cluster for RFDS monitoring.
#
# Prerequisites:
#   - kubectl (or kubectl.exe) configured for the kind cluster
#   - A running kind cluster with at least 1 CPU allocatable per node
#
# Note: The worker nodes in this Kind cluster have only ~1 CPU allocatable
# each. Prometheus (200m CPU, 256Mi) and Grafana (100m CPU, 128Mi) requests
# are kept minimal to fit within the cluster's limited resources.
#
# Usage: bash deploy_monitoring.sh
set -euo pipefail

KUBECTL="$(command -v kubectl 2>/dev/null || command -v kubectl.exe 2>/dev/null || true)"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
MANIFEST="${SCRIPT_DIR}/prometheus-grafana.yaml"
DASHBOARD="${SCRIPT_DIR}/grafana-dashboard.json"

if [ -z "$KUBECTL" ]; then
    echo "ERROR: kubectl (or kubectl.exe) not found in PATH."
    exit 1
fi

echo "=== Deploying Prometheus and Grafana to Kind cluster ==="
echo "Kubectl: $KUBECTL"
echo "Manifest: $MANIFEST"
echo ""

# Check cluster connectivity
echo "Checking cluster connectivity..."
$KUBECTL get nodes >/dev/null 2>&1 || {
    echo "ERROR: Cannot connect to Kubernetes cluster."
    exit 1
}
echo "Cluster reachable."
echo ""

# Apply manifests
echo "Applying Prometheus + Grafana manifests..."
$KUBECTL apply -f "$MANIFEST"
echo ""

# Wait for deployments to be ready
echo "Waiting for Prometheus deployment to be ready..."
$KUBECTL -n monitoring rollout status deployment/prometheus --timeout=120s || {
    echo "WARNING: Prometheus deployment did not become ready in 120s."
    echo "This may be due to resource constraints (1 CPU per node)."
}
echo ""

echo "Waiting for Grafana deployment to be ready..."
$KUBECTL -n monitoring rollout status deployment/grafana --timeout=120s || {
    echo "WARNING: Grafana deployment did not become ready in 120s."
    echo "This may be due to resource constraints (1 CPU per node)."
}
echo ""

# Show status
echo "=== Deployment status ==="
$KUBECTL -n monitoring get all
echo ""

# Port forwarding instructions
echo "=== Access ==="
echo "Prometheus:  kubectl port-forward svc/prometheus -n monitoring 9090:9090"
echo "Grafana:     kubectl port-forward svc/grafana -n monitoring 3000:3000"
echo "Grafana login: admin / admin"
echo ""
echo "To import the dashboard:"
echo "  1. Open Grafana at http://localhost:3000"
echo "  2. Log in as admin / admin"
echo "  3. Create a Prometheus data source at http://prometheus.monitoring.svc.cluster.local:9090"
echo "  4. Import $DASHBOARD"
echo ""
echo "Note: Prometheus scrapes the RFDS dispatcher at"
echo "      rfds-dispatcher.monitoring.svc.cluster.local:9091/metrics"
echo "      Start the dispatcher with --metrics-port 9091 to expose metrics."
echo ""
echo "Deployment complete."

#!/usr/bin/env bash
# Cleanup Prometheus and Grafana from the Kind cluster.
#
# Usage: bash cleanup_monitoring.sh
set -euo pipefail

KUBECTL="$(command -v kubectl 2>/dev/null || command -v kubectl.exe 2>/dev/null || true)"
SCRIPT_DIR="$(cd "$(dirname "$0)" && pwd)"
MANIFEST="${SCRIPT_DIR}/prometheus-grafana.yaml"

if [ -z "$KUBECTL" ]; then
    echo "ERROR: kubectl (or kubectl.exe) not found in PATH."
    exit 1
fi

echo "=== Cleaning up Prometheus and Grafana ==="

# Delete resources defined in the manifest
if [ -f "$MANIFEST" ]; then
    echo "Deleting resources from $MANIFEST..."
    $KUBECTL delete -f "$MANIFEST" --ignore-not-found=true || true
fi

# Also delete any remaining resources in the monitoring namespace
echo "Deleting monitoring namespace..."
$KUBECTL delete namespace monitoring --ignore-not-found=true || true

echo ""
echo "Cleanup complete."

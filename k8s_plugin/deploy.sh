#!/usr/bin/env bash
cd /home/chaitra/rfds-dev/k8s_plugin || exit 1
export PATH="$HOME/go/bin:$PATH"

echo "=== Building Docker image ==="
docker build -t rfds-scheduler:local . 2>&1

echo ""
echo "=== Loading image into kind ==="
kind load docker-image rfds-scheduler:local 2>&1

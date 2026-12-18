#!/usr/bin/env bash
cd /home/chaitra/rfds-dev/k8s_plugin || exit 1
export PATH="$HOME/go/bin:$PATH"

echo "=== go mod tidy ==="
go mod tidy 2>&1

echo ""
echo "=== go build ==="
go build -o rfds-scheduler . 2>&1

if [ -f rfds-scheduler ]; then
    echo ""
    echo "=== Build successful ==="
    ls -la rfds-scheduler
else
    echo ""
    echo "=== Build failed ==="
fi

echo ""
echo "=== Docker build ==="
docker build -t rfds-scheduler:local . 2>&1

echo ""
echo "=== kind load ==="
kind load docker-image rfds-scheduler:local 2>&1

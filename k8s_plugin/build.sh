#!/usr/bin/env bash
cd /home/chaitra/rfds-dev/k8s_plugin || exit 1
export PATH="/home/chaitra/go/bin:$PATH"
rm -f go.sum

echo "=== go mod tidy ==="
go mod tidy 2>&1

echo ""
echo "=== go build ==="
go build -o rfds-scheduler . 2>&1

if [ -f rfds-scheduler ]; then
    echo ""
    echo "=== Build successful ==="
    ls -la rfds-scheduler
    ./rfds-scheduler --help 2>&1 | head -5
else
    echo ""
    echo "=== Build failed ==="
fi

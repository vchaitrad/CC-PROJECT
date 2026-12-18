# RFDS Kubernetes Scheduler Framework Plugin

## Overview

This document describes the design and implementation of a Kubernetes
Scheduler Framework plugin for RFDS (Risk-Aware Fair Deadline Scheduler).

## Kubernetes Version

The target cluster runs Kubernetes v1.37.0 (Kind). The Scheduler Framework
v1 is supported, which allows writing plugins that implement extension points:
PreFilter, Filter, PostFilter, PreScore, Score, NormalizeScore, Reserve,
Permit, PreBind, PostBind, Bind, etc.

## Architecture

The RFDS scheduler plugin implements two extension points:

### Filter (feasibility check)

Implements Eq. (6) node feasibility:
- Check if node has enough free CPU and memory for the pod's requests
- Return Unschedulable if no node can fit

### Score (node ranking)

Implements Eq. (6) node scoring:
```
score(n) = (cpu_free - req_cpu) / cpu_total - (mem_free - req_mem) / mem_total
```
Return the minimum-residual-imbalance node first.

### Not implemented (future work)

- PreFilter: compute Eq. (3)/(Eq. (4)) deadline risk from per-node start delays
- Reserve: hold resources during binding
- Permit: allow/deny binding based on admission control
- PreBind/PostBind: fairness accounting start/stop
- Bind: bind pod to selected node (currently handled by default binder)

## Implementation approach

The plugin is written in Go and compiled into a custom kube-scheduler binary.
The custom scheduler replaces the default kube-scheduler in the Kind cluster.

Build process:
1. Write plugin Go code implementing `framework.FilterPlugin` and
   `framework.ScorePlugin`
2. Create a custom scheduler main that registers the RFDS plugin
3. Build the binary
4. Deploy as a DaemonSet or static pod replacing the default scheduler
5. Configure pods to use the custom scheduler via `schedulerName: rfds-scheduler`

## Limitations

- The Kind cluster nodes have only ~1 CPU allocatable each. Running a custom
  scheduler alongside the default scheduler may cause resource contention.
- The plugin runs outside the Python RFDS dispatcher, so it does not have
  access to the Python-side state (tenant fairness, admission decisions, etc.).
  It implements only the resource-feasibility aspect of RFDS.
- Full RFDS integration (deadline risk, fairness, admission control) would
  require the plugin to call out to an external RFDS service for decisions.

## Files

- `rfds_plugin.go` - Plugin implementation (Filter + Score)
- `scheduler_main.go` - Custom scheduler main program
- `go.mod` - Go module definition
- `build.sh` - Build script
- `deploy.yaml` - Kubernetes deployment manifests
- `DESIGN.md` - This document

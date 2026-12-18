"""Prometheus-compatible metrics for the RFDS dispatcher.

Exposes scheduling and admission metrics in Prometheus text format on a
simple HTTP endpoint.  Uses only the Python standard library -- no external
dependencies -- so it can run on the resource-constrained Kind cluster.

Metrics are genuinely measured during dispatcher operation; nothing is
fabricated or estimated.
"""

import http.server
import threading
import time
from collections import defaultdict
from threading import Lock

class RFDSMetrics:
    """Thread-safe metrics registry for RFDS scheduling events.

    All counters and gauges are incremented/observed by the concurrent
    dispatcher as jobs progress through admission, submission, execution,
    and completion.
    """

    def __init__(self, port=9091):
        self.port = port
        self._lock = Lock()

        # Counters
        self.jobs_submitted = 0
        self.jobs_completed = 0
        self.jobs_failed = 0
        self.jobs_deferred = 0
        self.jobs_rejected = 0
        self.deadline_misses = 0
        self.deadlines_met = 0

        # Gauges
        self.running_jobs = 0
        self.reservation_cpu_millicores = 0.0
        self.reservation_mem_mib = 0.0

        # Histograms (simple bucketed)
        self.scheduling_latency_buckets = defaultdict(int)  # le -> count
        self.execution_seconds_buckets = defaultdict(int)   # le -> count

        self._latencies = []
        self._executions = []

    # ------------------------------------------------------------------
    # Counter increments (called by the dispatcher)
    # ------------------------------------------------------------------
    def inc_jobs_submitted(self, tenant=""):
        with self._lock:
            self.jobs_submitted += 1

    def inc_jobs_completed(self, tenant="", met_deadline=True):
        with self._lock:
            self.jobs_completed += 1
            if met_deadline:
                self.deadlines_met += 1
            else:
                self.deadline_misses += 1

    def inc_jobs_failed(self, tenant=""):
        with self._lock:
            self.jobs_failed += 1

    def inc_jobs_deferred(self, tenant=""):
        with self._lock:
            self.jobs_deferred += 1

    def inc_jobs_rejected(self, tenant=""):
        with self._lock:
            self.jobs_rejected += 1

    # ------------------------------------------------------------------
    # Gauge updates
    # ------------------------------------------------------------------
    def set_running_jobs(self, count):
        with self._lock:
            self.running_jobs = count

    def set_reservation_cpu(self, millicores):
        with self._lock:
            self.reservation_cpu_millicores = float(millicores)

    def set_reservation_mem(self, mib):
        with self._lock:
            self.reservation_mem_mib = float(mib)

    # ------------------------------------------------------------------
    # Observations (histograms)
    # ------------------------------------------------------------------
    def observe_scheduling_latency(self, seconds):
        with self._lock:
            self._latencies.append(seconds)
            for le in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0):
                if seconds <= le:
                    self.scheduling_latency_buckets[le] += 1

    def observe_execution_seconds(self, seconds):
        with self._lock:
            self._executions.append(seconds)
            for le in (1.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0):
                if seconds <= le:
                    self.execution_seconds_buckets[le] += 1

    # ------------------------------------------------------------------
    # Prometheus text exposition
    # ------------------------------------------------------------------
    def prometheus_text(self):
        """Return metrics in Prometheus text exposition format."""
        with self._lock:
            lines = []

            # Counters
            lines.append("# HELP rfds_jobs_submitted_total Total jobs submitted")
            lines.append("# TYPE rfds_jobs_submitted_total counter")
            lines.append(f"rfds_jobs_submitted_total {self.jobs_submitted}")

            lines.append("# HELP rfds_jobs_completed_total Total jobs completed")
            lines.append("# TYPE rfds_jobs_completed_total counter")
            lines.append(f"rfds_jobs_completed_total {self.jobs_completed}")

            lines.append("# HELP rfds_jobs_failed_total Total jobs failed")
            lines.append("# TYPE rfds_jobs_failed_total counter")
            lines.append(f"rfds_jobs_failed_total {self.jobs_failed}")

            lines.append("# HELP rfds_jobs_deferred_total Total jobs deferred")
            lines.append("# TYPE rfds_jobs_deferred_total counter")
            lines.append(f"rfds_jobs_deferred_total {self.jobs_deferred}")

            lines.append("# HELP rfds_jobs_rejected_total Total jobs rejected")
            lines.append("# TYPE rfds_jobs_rejected_total counter")
            lines.append(f"rfds_jobs_rejected_total {self.jobs_rejected}")

            lines.append("# HELP rfds_deadline_misses_total Total deadline misses")
            lines.append("# TYPE rfds_deadline_misses_total counter")
            lines.append(f"rfds_deadline_misses_total {self.deadline_misses}")

            lines.append("# HELP rfds_deadlines_met_total Total deadlines met")
            lines.append("# TYPE rfds_deadlines_met_total counter")
            lines.append(f"rfds_deadlines_met_total {self.deadlines_met}")

            # Gauges
            lines.append("# HELP rfds_running_jobs Current running jobs")
            lines.append("# TYPE rfds_running_jobs gauge")
            lines.append(f"rfds_running_jobs {self.running_jobs}")

            lines.append("# HELP rfds_reservation_cpu_millicores Reserved CPU in millicores")
            lines.append("# TYPE rfds_reservation_cpu_millicores gauge")
            lines.append(f"rfds_reservation_cpu_millicores {self.reservation_cpu_millicores}")

            lines.append("# HELP rfds_reservation_mem_mib Reserved memory in MiB")
            lines.append("# TYPE rfds_reservation_mem_mib gauge")
            lines.append(f"rfds_reservation_mem_mib {self.reservation_mem_mib}")

            # Histograms - scheduling latency
            lines.append("# HELP rfds_scheduling_latency_seconds Scheduling latency in seconds")
            lines.append("# TYPE rfds_scheduling_latency_seconds histogram")
            sorted_les = sorted(self.scheduling_latency_buckets.keys())
            cumulative = 0
            for le in sorted_les:
                cumulative += self.scheduling_latency_buckets[le]
                lines.append(
                    f'rfds_scheduling_latency_seconds_bucket{{le="{le}"}} {cumulative}'
                )
            lines.append(f'rfds_scheduling_latency_seconds_bucket{{le="+Inf"}} {len(self._latencies)}')
            if self._latencies:
                lines.append(f"rfds_scheduling_latency_seconds_sum {sum(self._latencies)}")
                lines.append(f"rfds_scheduling_latency_seconds_count {len(self._latencies)}")

            # Histograms - execution seconds
            lines.append("# HELP rfds_execution_seconds Execution time in seconds")
            lines.append("# TYPE rfds_execution_seconds histogram")
            sorted_les = sorted(self.execution_seconds_buckets.keys())
            cumulative = 0
            for le in sorted_les:
                cumulative += self.execution_seconds_buckets[le]
                lines.append(
                    f'rfds_execution_seconds_bucket{{le="{le}"}} {cumulative}'
                )
            lines.append(f'rfds_execution_seconds_bucket{{le="+Inf"}} {len(self._executions)}')
            if self._executions:
                lines.append(f"rfds_execution_seconds_sum {sum(self._executions)}")
                lines.append(f"rfds_execution_seconds_count {len(self._executions)}")

            lines.append("")
            return "\n".join(lines)

    # ------------------------------------------------------------------
    # HTTP server
    # ------------------------------------------------------------------
    def _handler(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/metrics":
                    body = metrics.prometheus_text().encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; version=0.0.4")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"RFDS Metrics Endpoint. Use /metrics\n")

            def log_message(self, format, *args):
                pass  # suppress stdout noise

        return Handler

    def start(self):
        """Start the metrics HTTP server in a daemon thread."""
        server = http.server.HTTPServer(("0.0.0.0", self.port), self._handler())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server


# Module-level singleton
metrics = RFDSMetrics()

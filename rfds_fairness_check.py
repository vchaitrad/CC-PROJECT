from unittest.mock import patch

from rfds_integrated import RFDSScheduler


def make_scheduler(weights=None):
    scheduler = RFDSScheduler.__new__(RFDSScheduler)
    scheduler.cpu_capacity = 4000.0
    scheduler.mem_capacity = 5.32
    scheduler.tenant_weights = weights or {
        "tenant-A": 1.0,
        "tenant-B": 1.0
    }
    scheduler.lambda_fairness = 1.0
    scheduler.tenant_usage = {}
    scheduler.active_usage = {}
    scheduler.dominant_share_seconds = {
        tenant: 0.0 for tenant in scheduler.tenant_weights
    }
    scheduler._last_fairness_time = 0.0

    for tenant in scheduler.tenant_weights:
        scheduler.tenant_usage[tenant] = {"cpu": 0.0, "mem": 0.0}
        scheduler.active_usage[tenant] = {"cpu": 0.0, "mem": 0.0}

    return scheduler


# Active dominant-share-seconds:
# 1000m / 4000m * 10 seconds = 2.5.
s = make_scheduler()
with patch("rfds_integrated.time.monotonic", side_effect=[0.0, 10.0]):
    s.start_active_usage("tenant-A", 1000, 1.0)
    s.stop_active_usage("tenant-A", 1000, 1.0)

assert abs(s.dominant_share_seconds["tenant-A"] - 2.5) < 1e-9
assert s.dominant_share_seconds["tenant-B"] == 0.0
assert s.active_usage["tenant-A"] == {"cpu": 0.0, "mem": 0.0}

# Reserved resources must not accrue fairness service.
s = make_scheduler()
s.tenant_usage["tenant-A"] = {"cpu": 2000.0, "mem": 2.0}
s._advance_fairness_clock(now=10.0)
assert s.dominant_share_seconds["tenant-A"] == 0.0

# Jain index: equal service gives 1; a 3:1 split gives 0.8.
s.dominant_share_seconds = {"tenant-A": 2.0, "tenant-B": 2.0}
assert abs(s.jain_fairness_index() - 1.0) < 1e-9

s.dominant_share_seconds = {"tenant-A": 3.0, "tenant-B": 1.0}
assert abs(s.jain_fairness_index() - 0.8) < 1e-9

# Weighted Eq. (2): service proportional to weights gives equal x values.
s = make_scheduler({"tenant-A": 1.0, "tenant-B": 2.0})
s.dominant_share_seconds = {"tenant-A": 1.0, "tenant-B": 2.0}
assert abs(
    s.weighted_service_value("tenant-A")
    - s.weighted_service_value("tenant-B")
) < 1e-9
assert abs(s.jain_fairness_index() - 1.0) < 1e-9

# Invalid weights must be rejected.
try:
    s.register_tenant("tenant-C", weight=0)
    raise AssertionError("Zero weight was incorrectly accepted")
except ValueError:
    pass

print("PASS: active dominant-share-seconds")
print("PASS: reserved resources excluded from fairness")
print("PASS: weighted Eq. (2) service values")
print("PASS: Jain index uses weighted service values")
print("PASS: invalid tenant weights rejected")

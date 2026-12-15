"""Turn per-minute metric rows into the facts the incident policy asks about."""
from datetime import datetime, timedelta
from statistics import mean, median

ERROR_LIMIT_PCT = 3.0      # IP5: errors above 3% are abnormal
LATENCY_FACTOR = 2         # IP5: p95 above twice normal is abnormal
MIN_MINUTES_IN_HOUR = 30   # IP2: "most of that hour is missing"
MEM_LIMIT_PCT = 90         # IP7; "climbed steadily" = each of the last four half hours is higher than the one before
CPU_LIMIT_PCT = 90         # IP8
TRAFFIC_FACTOR = 1.5       # IP8 "well above normal"
RECENT_ROWS = 5            # "now" is the average of the last 5 minutes


def minutes_before(moment: str, minutes: int) -> str:
    return (datetime.fromisoformat(moment) - timedelta(minutes=minutes)).isoformat(timespec="minutes")


def analyze(rows: list[dict], fired_at: str) -> dict:
    """rows: one service's metrics up to fired_at, oldest first, ideally the previous 24 hours."""
    hour_start = minutes_before(fired_at, 60)
    in_hour = [r for r in rows if r["ts"] > hour_start]
    # "Normal" is the median of everything before the hour being investigated.
    baseline = [r for r in rows if r["ts"] <= hour_start] or rows
    report = {
        "minutes_in_last_hour": len(in_hour),
        "enough_data": len(in_hour) >= MIN_MINUTES_IN_HOUR,
        "onset": None,
        "memory_leak": False,
        "load_saturation": False,
    }
    if not rows:
        return report

    normal_p95 = median(r["p95_latency_ms"] for r in baseline)
    normal_rps = median(r["rps"] for r in baseline)

    # IP5 "start": the first minute of the abnormal run that is still going on when the alert fires.
    for row in reversed(rows):
        if row["error_rate_pct"] <= ERROR_LIMIT_PCT and row["p95_latency_ms"] <= LATENCY_FACTOR * normal_p95:
            break
        report["onset"] = row["ts"]

    recent = rows[-RECENT_ROWS:]
    now = {k: round(mean(r[k] for r in recent), 1)
           for k in ("error_rate_pct", "p95_latency_ms", "cpu_pct", "mem_pct", "rps")}

    half_hours = [
        [r["mem_pct"] for r in rows
         if minutes_before(fired_at, start) < r["ts"] <= minutes_before(fired_at, start - 30)]
        for start in (120, 90, 60, 30)
    ]
    mem_means = [round(mean(block), 1) for block in half_hours if block]
    traffic_ratio = round(now["rps"] / normal_rps, 2) if normal_rps else 0.0

    report.update(
        now=now,
        normal_p95_ms=normal_p95,
        traffic_ratio=traffic_ratio,
        memory_half_hour_means=mem_means,
        memory_leak=(
            len(mem_means) == 4
            and now["mem_pct"] > MEM_LIMIT_PCT
            and all(later > earlier for earlier, later in zip(mem_means, mem_means[1:]))
        ),
        load_saturation=now["cpu_pct"] > CPU_LIMIT_PCT and traffic_ratio >= TRAFFIC_FACTOR,
    )
    return report

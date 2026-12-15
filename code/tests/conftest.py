"""A tiny synthetic data pack with the same tables and folders as the real one."""
import sqlite3
from datetime import datetime, timedelta

import pytest

FIRED = "2026-01-02T12:00"

SCHEMA = """
CREATE TABLE services (service TEXT, team TEXT, tier INTEGER);
CREATE TABLE dependencies (service TEXT, depends_on TEXT);
CREATE TABLE alerts (alert_id TEXT, fired_at TEXT, service TEXT, metric TEXT, value REAL, threshold REAL, severity TEXT);
CREATE TABLE metrics (ts TEXT, service TEXT, error_rate_pct REAL, p95_latency_ms INTEGER, cpu_pct REAL, mem_pct REAL, rps INTEGER);
CREATE TABLE deployments (deploy_id TEXT, service TEXT, version TEXT, deployed_at TEXT, author TEXT, commit_message TEXT);
CREATE TABLE config_changes (change_id TEXT, service TEXT, key TEXT, old_value TEXT, new_value TEXT, changed_at TEXT, changed_by TEXT);
CREATE TABLE external_status (provider TEXT, service_affected TEXT, start_at TEXT, end_at TEXT, status TEXT);
CREATE TABLE allowed_fixes (service TEXT, fix TEXT, notes TEXT);
"""


def at(minutes_before_alert: int) -> str:
    moment = datetime.fromisoformat(FIRED) - timedelta(minutes=minutes_before_alert)
    return moment.isoformat(timespec="minutes")


@pytest.fixture
def pack(tmp_path):
    (tmp_path / "data").mkdir()
    con = sqlite3.connect(tmp_path / "data" / "ops.sqlite")
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO services VALUES (?,?,?)", [("shop", "Store", 1), ("pay", "Pay", 1), ("bank", "Pay", 2)])
    con.executemany("INSERT INTO dependencies VALUES (?,?)", [("shop", "pay"), ("pay", "bank"), ("bank", "shop")])
    con.execute("INSERT INTO alerts VALUES ('ALR-1', ?, 'shop', 'error_rate_pct', 9.0, 5.0, 'P1')", (FIRED,))
    # "shop" starts failing 5 minutes before the alert.
    con.executemany(
        "INSERT INTO metrics VALUES (?,?,?,?,?,?,?)",
        [(at(m), "shop", 9.0 if m <= 5 else 0.5, 200, 40.0, 50.0, 100) for m in range(180, -1, -1)],
    )
    con.executemany(
        "INSERT INTO deployments VALUES (?,?,?,?,?,?)",
        [("DEP-1", "bank", "v2", at(60), "a", "in window"), ("DEP-2", "shop", "v3", at(61), "a", "too old"),
         ("DEP-3", "shop", "v4", at(-1), "a", "after the alert")],
    )
    con.execute("INSERT INTO config_changes VALUES ('CHG-1', 'pay', 'retry.max', '3', '0', ?, 'b')", (at(8),))
    con.executemany(
        "INSERT INTO external_status VALUES (?,?,?,?,?)",
        [("Gateway", "bank", at(90), at(59), "degraded"), ("Gateway", "bank", at(30), at(20), "maintenance"),
         ("Other", "bank", at(200), at(61), "outage")],
    )
    con.execute("INSERT INTO allowed_fixes VALUES ('shop', 'rollback', 'Previous version')")
    con.commit()
    con.close()

    docs = tmp_path / "docs"
    for folder in ("runbooks", "postmortems", "change_notes"):
        (docs / folder).mkdir(parents=True)
    (docs / "incident_policy.md").write_text(
        "# Policy\n\n## IP1. Purpose\nFind the cause.\n\n## IP7. Memory leaks\nMemory climbing means a leak.\n",
        encoding="utf-8")
    (docs / "runbooks" / "shop.md").write_text("# Runbook: shop\n\nCheck the deployment first.\n", encoding="utf-8")
    (docs / "postmortems" / "PM-1.md").write_text(
        "# Postmortem PM-1\n\n**Service:** pay\n\nRetries set to zero broke payments.\n", encoding="utf-8")
    (docs / "change_notes" / "CHG-1.md").write_text(
        "# Change note CHG-1\n\n**Service:** pay\n\nReduce retry noise.\n", encoding="utf-8")
    return tmp_path

from pathlib import Path

import pytest

from app.signals import analyze
from app.tools import OpsTools, ToolError
from conftest import FIRED, at

REAL_PACK = Path(__file__).resolve().parents[2]


@pytest.fixture
def tools(pack):
    return OpsTools(pack)


def rows(n, **overrides):
    """n one-per-minute metric rows ending at the alert; overrides are functions of 'minutes before alert'."""
    base = {"error_rate_pct": 0.5, "p95_latency_ms": 200, "cpu_pct": 40.0, "mem_pct": 50.0, "rps": 100}
    return [{"ts": at(m), **base, **{k: f(m) for k, f in overrides.items()}} for m in range(n - 1, -1, -1)]


def test_alert_is_looked_up_by_id(tools):
    assert tools.get_alert("ALR-1")["service"] == "shop"


def test_unknown_alert_is_a_tool_error(tools):
    with pytest.raises(ToolError, match="ALR-404"):
        tools.get_alert("ALR-404")


def test_dependencies_are_followed_indirectly_and_cycles_end(tools):
    assert tools.get_dependencies("shop") == ["pay", "bank"]


def test_changes_cover_dependencies_within_60_minutes_oldest_first(tools):
    assert [c["id"] for c in tools.get_changes("shop", FIRED)] == ["DEP-1", "CHG-1"]


def test_provider_incidents_overlap_the_hour_and_skip_maintenance(tools):
    found = tools.get_provider_incidents("shop", FIRED)
    assert [(p["provider"], p["status"]) for p in found] == [("Gateway", "degraded")]


def test_allowed_fixes_are_listed_per_service(tools):
    assert tools.get_allowed_fixes("shop") == ["rollback"]


def test_metric_analysis_reports_when_the_abnormal_run_started(tools):
    report = tools.analyze_metrics("shop", FIRED)
    assert report["onset"] == at(5)
    assert report["enough_data"] is True
    assert report["memory_leak"] is False
    assert report["load_saturation"] is False


def test_no_rows_means_not_enough_data(tools):
    report = tools.analyze_metrics("pay", FIRED)
    assert report["enough_data"] is False
    assert report["onset"] is None


def test_onset_ignores_an_earlier_run_that_recovered():
    data = rows(120, error_rate_pct=lambda m: 9.0 if m <= 3 or 40 <= m <= 50 else 0.5)
    assert analyze(data, FIRED)["onset"] == at(3)


def test_latency_above_twice_normal_counts_as_abnormal():
    data = rows(180, p95_latency_ms=lambda m: 401 if m <= 7 else 200)
    assert analyze(data, FIRED)["onset"] == at(7)


def test_steady_two_hour_climb_above_90_is_a_memory_leak():
    assert analyze(rows(180, mem_pct=lambda m: 95 - m * 0.2), FIRED)["memory_leak"] is True


def test_a_slow_but_steady_climb_above_90_is_still_a_leak():
    slow = rows(180, mem_pct=lambda m: 92.3 - 0.7 * (m // 30))   # half-hour means 90.2, 90.9, 91.6, 92.3
    assert analyze(slow, FIRED)["memory_leak"] is True


@pytest.mark.parametrize("minutes, enough", [(29, False), (30, True)])
def test_half_an_hour_of_metrics_is_the_least_that_counts_as_data(minutes, enough):
    assert analyze(rows(minutes), FIRED)["enough_data"] is enough


def test_a_service_name_from_the_database_cannot_lead_outside_the_runbook_folder(pack):
    import sqlite3
    with sqlite3.connect(pack / "data" / "ops.sqlite") as con:
        con.execute("INSERT INTO services VALUES ('../incident_policy', 'x', 1)")
    with pytest.raises(ToolError):
        OpsTools(pack).read_runbook("../incident_policy")


def test_high_but_flat_memory_is_not_a_leak():
    assert analyze(rows(180, mem_pct=lambda m: 93.0), FIRED)["memory_leak"] is False


def test_high_cpu_needs_high_traffic_to_be_load():
    busy = rows(180, cpu_pct=lambda m: 95.0 if m <= 10 else 40.0, rps=lambda m: 200 if m <= 10 else 100)
    quiet = rows(180, cpu_pct=lambda m: 95.0 if m <= 10 else 40.0)
    assert analyze(busy, FIRED)["load_saturation"] is True
    assert analyze(quiet, FIRED)["load_saturation"] is False


def test_documents_are_read_through_tools(tools):
    assert "Check the deployment first" in tools.read_runbook("shop")["text"]
    assert tools.read_runbook("shop")["id"] == "runbooks/shop"
    assert "Reduce retry noise" in tools.read_change_note("CHG-1")["text"]
    assert tools.read_change_note("CHG-999") is None
    assert "IP7" in tools.read_policy()["text"]


def test_postmortems_are_found_by_service(tools):
    assert [p["id"] for p in tools.read_postmortems("pay")] == ["PM-1"]
    assert tools.read_postmortems("shop") == []


@pytest.mark.parametrize("name", ["../incident_policy", "shop/../../secret", "nope"])
def test_runbook_names_cannot_leave_their_folder(tools, name):
    with pytest.raises(ToolError):
        tools.read_runbook(name)


def test_change_note_ids_cannot_leave_their_folder(tools):
    with pytest.raises(ToolError):
        tools.read_change_note("../incident_policy")


# The real pack (read-only): each sample cause starts within 15 minutes after its change.
@pytest.mark.parametrize("alert_id, service, onset", [
    ("ALR-0137", "checkout-api", "2026-10-12T16:55"),
    ("ALR-0143", "payment-adapter", "2026-10-13T12:45"),
    ("ALR-0131", "inventory-service", "2026-10-12T02:20"),
])
def test_real_pack_onsets(alert_id, service, onset):
    real = OpsTools(REAL_PACK)
    assert real.analyze_metrics(service, real.get_alert(alert_id)["fired_at"])["onset"] == onset


def test_real_pack_signals_for_load_leak_and_missing_data():
    real = OpsTools(REAL_PACK)

    def report(alert_id):
        alert = real.get_alert(alert_id)
        return real.analyze_metrics(alert["service"], alert["fired_at"])

    assert report("ALR-0144")["load_saturation"] is True
    assert report("ALR-0105")["memory_leak"] is True
    assert report("ALR-0127")["memory_leak"] is True
    assert report("ALR-0121")["enough_data"] is False

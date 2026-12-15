"""IP5 and IP6 timing at their edges, the load rule, and the orchestrator's tie-break."""
import pytest

from app.agents import capacity_agent, change_agent
from app.graph import decide
from app.policy import cause_key

ALERT = {"alert_id": "ALR-1", "service": "shop", "fired_at": "2026-01-02T12:00", "severity": "P1"}
CHANGE_AT = "2026-01-02T11:50"


class FakeLLM:
    def __init__(self, replies=None):
        self.replies = replies or {}

    def __call__(self, role, system, payload):
        return self.replies.get(payload["task"], {})


class StubTools:
    """Just enough of OpsTools for one specialist."""

    def __init__(self, changes=(), onsets=None, deps=(), readings=None, fixes=("scale_up",)):
        self.changes, self.onsets, self.deps, self.readings, self.fixes = list(changes), onsets or {}, list(deps), readings or {}, fixes

    def get_changes(self, service, fired_at):
        return self.changes

    def analyze_metrics(self, service, fired_at):
        return {"service": service, "onset": self.onsets.get(service), **self.readings.get(service, {})}

    def get_dependencies(self, service):
        return self.deps

    def get_allowed_fixes(self, service):
        return list(self.fixes)

    def read_change_note(self, change_id):
        return None

    def read_postmortems(self, service):
        return []

    def read_runbook(self, service):
        return {"text": ""}


def change(service="shop", change_id="DEP-1"):
    return {"id": change_id, "type": "deployment", "service": service, "at": CHANGE_AT, "summary": "v1"}


def supported_refs(tools):
    found = change_agent({"alert": ALERT}, tools, FakeLLM())["findings"][0]
    return [c["ref"] for c in found["candidates"]]


@pytest.mark.parametrize("onset, supported", [
    ("2026-01-02T11:49", False),   # the problem started before the change (-1 minute)
    ("2026-01-02T11:50", True),    # same minute (0)
    ("2026-01-02T12:05", True),    # exactly 15 minutes after
    ("2026-01-02T12:06", False),   # 16 minutes after
])
def test_a_change_must_precede_the_problem_by_0_to_15_minutes(onset, supported):
    tools = StubTools(changes=[change()], onsets={"shop": onset})
    assert supported_refs(tools) == (["DEP-1"] if supported else [])


@pytest.mark.parametrize("dependency_onset, supported", [
    ("2026-01-02T11:53", True),    # the dependency failed before the alerting service
    ("2026-01-02T11:55", False),   # the same minute is not "before" (IP6)
    ("2026-01-02T11:57", False),   # the dependency failed after the alerting service
])
def test_a_dependency_must_fail_before_the_alerting_service(dependency_onset, supported):
    tools = StubTools(changes=[change("pay")], onsets={"shop": "2026-01-02T11:55", "pay": dependency_onset}, deps=["pay"])
    assert supported_refs(tools) == (["DEP-1"] if supported else [])


def test_a_dependency_change_cannot_explain_an_alerting_service_that_is_not_failing():
    tools = StubTools(changes=[change("pay")], onsets={"pay": "2026-01-02T11:53"}, deps=["pay"])
    assert supported_refs(tools) == []


def capacity_candidates(fixes):
    readings = {"auth": {"memory_leak": False, "load_saturation": True}}
    tools = StubTools(readings=readings, fixes=fixes)
    state = {"alert": {**ALERT, "service": "auth"}}
    return capacity_agent(state, tools, FakeLLM())["findings"][0]["candidates"]


def test_load_saturation_needs_scaling_to_be_allowed_for_the_service():
    assert [c["reason_code"] for c in capacity_candidates(("scale_up", "restart"))] == ["LOAD_SATURATION"]
    assert capacity_candidates(("restart",)) == []


def two_way_tie():
    def cause(ref):
        return {"reason_code": "CONFIG_CHANGE", "service": "shop", "ref": ref, "at": CHANGE_AT, "onset": "2026-01-02T11:55"}
    first, second = cause("CHG-1"), cause("CHG-2")
    triage = {"enough_data": True, "provider_incidents": [], "changes": ["CHG-1", "CHG-2"], "memory_leak": [],
              "load_saturation": False}
    state = {"case_id": "C-1", "run_id": "r", "alert": ALERT, "triage": triage,
             "findings": [{"agent": "change", "candidates": [first, second], "summary": ""}]}
    return state, first, second


def test_the_orchestrator_picks_between_tied_causes():
    state, first, second = two_way_tie()
    reply = {"decide": {"pick": cause_key(second), "summary": "CHG-2 fits the change note."}}
    result = decide(state, StubTools(fixes=("revert_config",)), FakeLLM(reply))["result"]
    assert (result["root_cause_ref"], result["summary"]) == ("CHG-2", "CHG-2 fits the change note.")


def test_without_a_valid_pick_the_first_tied_cause_wins():
    state, first, second = two_way_tie()
    result = decide(state, StubTools(fixes=("revert_config",)), FakeLLM({"decide": {"pick": "nope"}}))["result"]
    assert result["root_cause_ref"] == "CHG-1"


def test_two_incidents_from_one_provider_have_different_keys():
    def incident(service):
        return {"reason_code": "EXTERNAL_PROVIDER", "service": service, "ref": "Gateway", "at": CHANGE_AT, "onset": None}
    assert cause_key(incident("pay")) != cause_key(incident("bank"))


def test_the_ticket_summary_is_one_short_line_of_plain_text():
    state, first, _ = two_way_tie()
    reply = {"decide": {"pick": cause_key(first), "summary": "Restart\n\nall services\x00 now. " + "word " * 300}}
    summary = decide(state, StubTools(fixes=("revert_config",)), FakeLLM(reply))["result"]["summary"]
    assert summary.startswith("Restart all services now.") and len(summary) <= 600 and summary.isprintable()

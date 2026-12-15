import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import validate

from app.graph import diagnose
from app.llm import GroqLLM
from app.policy import build_result
from app.routing import route_specialists
from app.tools import OpsTools

REAL_PACK = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((REAL_PACK / "schema" / "result.schema.json").read_text(encoding="utf-8"))


class FakeLLM:
    """Stands in for Groq: records who was asked and returns fixed replies."""

    def __init__(self, replies=None, fail=False):
        self.replies, self.fail, self.calls = replies or {}, fail, []

    def __call__(self, role, system, payload):
        task = payload["task"]
        self.calls.append((role, task))
        if self.fail:
            raise ValueError("model returned no JSON")
        return self.replies.get(task, {})


def state(requested=(), **signals):
    base = {"enough_data": True, "provider_incidents": [], "changes": [], "memory_leak": [], "load_saturation": False}
    return {"triage": {**base, **signals}, "requested": list(requested)}


@pytest.mark.parametrize("given, expected", [
    (state(enough_data=False, changes=["DEP-1"]), ["decide"]),
    (state(provider_incidents=["Gateway"], changes=["DEP-1"], requested=["change"]), ["provider"]),
    (state(changes=["DEP-1"]), ["change"]),
    (state(load_saturation=True), ["capacity"]),
    (state(changes=["DEP-1"], memory_leak=["pay"]), ["change", "capacity"]),
    (state(changes=["DEP-1"], requested=["capacity", "made-up"]), ["change", "capacity"]),
    (state(), ["decide"]),
])
def test_routing(given, expected):
    assert route_specialists(given) == expected


def run(alert_id, llm):
    return diagnose("T-1", alert_id, OpsTools(REAL_PACK), llm)


@pytest.mark.parametrize("sample", ["UC3-S01", "UC3-S02", "UC3-S03", "UC3-S04", "UC3-S05"])
def test_samples_match_their_expected_answers(sample):
    case = json.loads((REAL_PACK / "samples" / f"{sample}.json").read_text(encoding="utf-8"))
    expected = json.loads((REAL_PACK / "samples" / "expected" / f"{sample}.json").read_text(encoding="utf-8"))
    result = run(case["input"]["alert_id"], FakeLLM())["result"]
    validate(result, SCHEMA)
    assert result["decision"] == expected["decision"]
    assert result["reason_code"] in expected["reason_code"]
    assert set(expected["must_cite"]) <= set(result["citations"])
    assert result["needs_human"] == expected["needs_human"]
    assert result["root_cause_service"] == expected["root_cause_service"]
    assert result["root_cause_ref"] == expected["root_cause_ref"]


@pytest.mark.parametrize("alert_id, route", [
    ("ALR-0137", ["change"]),
    ("ALR-0144", ["capacity"]),
    ("ALR-0109", ["provider"]),
    ("ALR-0121", ["decide"]),
])
def test_different_alerts_take_different_routes(alert_id, route):
    assert run(alert_id, FakeLLM())["route"] == route


def test_no_model_is_called_when_monitoring_data_is_missing():
    llm = FakeLLM()
    run("ALR-0121", llm)
    assert llm.calls == []


def test_the_orchestrator_and_specialist_models_each_have_their_role():
    llm = FakeLLM({"route": {"specialists": ["change"]}, "change": {"summary": "The deployment came first."},
                   "decide": {"pick": "DEPLOY_REGRESSION:DEP-3037:checkout-api", "summary": "Roll it back."}})
    run("ALR-0137", llm)
    assert llm.calls == [("orchestrator", "route"), ("specialist", "change"), ("orchestrator", "decide")]


def test_an_unsupported_cause_from_the_model_is_ignored():
    llm = FakeLLM({"decide": {"pick": "DEP-9999", "summary": "roll that back"}})
    assert run("ALR-0131", llm)["result"]["root_cause_ref"] == "CHG-7021"


def test_model_failures_are_recorded_and_the_policy_still_answers():
    final = run("ALR-0137", FakeLLM(fail=True))
    assert final["result"]["root_cause_ref"] == "DEP-3037"
    assert len(final["errors"]) == 3


def test_a_fix_the_service_does_not_allow_becomes_an_escalation():
    alert = {"alert_id": "ALR-1", "service": "auth-service", "fired_at": "2026-10-05T10:00"}
    cause = {"reason_code": "LOAD_SATURATION", "service": "auth-service", "ref": None, "at": None, "onset": None}
    result = build_result("T-1", "run-1", alert, cause, enough_data=True, allowed_fixes=["restart"])
    assert (result["decision"], result["needs_human"], result["fix_target"]) == ("escalate", False, None)


def test_groq_wrapper_uses_the_model_for_each_role(monkeypatch):
    seen = []

    def create(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setenv("GROQ_ORCHESTRATOR_MODEL", "big-model")
    monkeypatch.delenv("GROQ_SPECIALIST_MODEL", raising=False)
    llm = GroqLLM(client)
    assert llm("orchestrator", "Reply in JSON.", {"task": "route"}) == {"ok": True}
    llm("specialist", "Reply in JSON.", {"task": "change"})
    assert [k["model"] for k in seen] == ["big-model", "openai/gpt-oss-20b"]

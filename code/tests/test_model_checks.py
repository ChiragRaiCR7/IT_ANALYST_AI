"""Part A of the brief: "agent answers are checked, and retried if wrong" and "every model call is logged"."""
import json
from pathlib import Path

import groq
import httpx
import pytest

from app import llm as llm_module
from app import runner
from app.graph import diagnose
from app.llm import ask
from app.tools import OpsTools, ToolError

REAL_PACK = Path(__file__).resolve().parents[2]
GOOD = {"route": {"specialists": ["change"], "why": "a change is in the window"},
        "change": {"summary": "DEP-3037 came first."}, "provider": {"summary": "The provider was down."},
        "capacity": {"summary": "No leak."},
        "decide": {"pick": "DEPLOY_REGRESSION:DEP-3037:checkout-api", "summary": "DEP-3037 broke checkout."}}


class ScriptedLLM:
    """Answers each task from a list, one reply per call; the last reply repeats."""

    def __init__(self, **scripts):
        self.scripts, self.asked = {**{k: [v] for k, v in GOOD.items()}, **scripts}, []

    def __call__(self, role, system, payload):
        self.asked.append(payload)
        script = self.scripts[payload["task"]]
        reply = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def run(alert_id, llm):
    return diagnose("T-1", alert_id, OpsTools(REAL_PACK), llm)


def test_a_wrong_answer_is_sent_back_once_with_the_reason():
    llm = ScriptedLLM(change=[{"summary": ""}, GOOD["change"]])
    final = run("ALR-0137", llm)
    again = [p for p in llm.asked if p["task"] == "change"]
    assert len(again) == 2 and "summary" in again[1]["previous_answer_rejected"]
    assert final["findings"][0]["summary"] == "DEP-3037 came first."
    assert final["errors"] == []


def test_broken_json_is_retried():
    final = run("ALR-0137", ScriptedLLM(route=[ValueError("no JSON"), GOOD["route"]]))
    assert final["requested"] == ["change"] and final["errors"] == []


def test_an_answer_that_stays_wrong_is_dropped_and_recorded():
    llm = ScriptedLLM(decide=[{"pick": "DEPLOY_REGRESSION:DEP-9999:checkout-api", "summary": "Roll back DEP-9999."}])
    final = run("ALR-0137", llm)
    assert [p["task"] for p in llm.asked].count("decide") == 2
    assert final["result"]["root_cause_ref"] == "DEP-3037"
    assert "DEP-9999" not in final["result"]["summary"]     # a ticket must not argue for a different fix
    assert len(final["errors"]) == 1


def test_an_unknown_specialist_is_a_wrong_answer():
    final = run("ALR-0137", ScriptedLLM(route=[{"specialists": ["database"]}, GOOD["route"]]))
    assert final["requested"] == ["change"]


@pytest.mark.parametrize("text, accepted", [
    ("DEP-1 caused it.", True),
    ("DEP-2 caused it.", False),
    ("DEP‑2 caused it.", False),   # models often write a non-breaking hyphen
    ("  ", False),
])
def test_a_summary_may_only_name_ids_from_the_evidence(text, accepted):
    assert (llm_module.check_summary({"changes": ["DEP-1"]})({"summary": text}) is None) is accepted


def test_a_rate_limit_is_not_asked_again_because_the_sdk_already_waited():
    request = httpx.Request("POST", "https://api.groq.com/x")
    calls = []

    def limited(role, system, payload):
        calls.append(payload)
        raise groq.RateLimitError("slow down", response=httpx.Response(429, request=request), body=None)

    reply, errors = ask(limited, "specialist", "x", {"task": "change"})
    assert (reply, len(errors), len(calls)) == ({}, 1, 1)


def test_the_groq_account_id_is_never_recorded():
    text = "Rate limit reached for model `m` in organization `org_01abcXYZ` service tier"
    final = run("ALR-0137", ScriptedLLM(route=[ValueError(text)]))
    assert "org_01abcXYZ" not in json.dumps(final) and "org_[hidden]" in final["errors"][0]


def test_every_model_call_is_in_the_run_state_including_the_rejected_one():
    final = run("ALR-0137", ScriptedLLM(change=[{"summary": ""}, GOOD["change"]]))
    calls = final["model_calls"]
    assert [c["task"] for c in calls] == ["route", "change", "change", "decide"]
    assert all({"at", "role", "model", "seconds", "system", "payload"} <= set(c) for c in calls)
    assert calls[2]["reply"] == GOOD["change"]


def test_a_failed_model_call_is_logged_with_its_error():
    final = run("ALR-0137", ScriptedLLM(route=[ValueError("no JSON")]))
    assert "no JSON" in final["model_calls"][0]["error"]


@pytest.mark.parametrize("alert_id, words", [
    ("ALR-0121", ["restore monitoring", "order-service"]),              # IP2
    ("ALR-0109", ["ticket with the vendor", "TextRelay"]),              # IP3
    ("ALR-0137", ["Roll back DEP-3037", "on-call engineer approves"]),  # IP10, IP11
    ("ALR-0114", ["No supported cause"]),                               # IP9
])
def test_the_result_says_what_the_policy_requires_next(alert_id, words):
    step = run(alert_id, ScriptedLLM(route=[{"specialists": []}]))["result"]["next_step"]
    assert all(word in step for word in words), step


def test_a_ticket_never_has_an_empty_description(tmp_path):
    final = run("ALR-0121", ScriptedLLM())
    runner.write_mock(tmp_path, final["result"], final["alert"])
    ticket = json.loads((tmp_path / "itsm_incidents.jsonl").read_text(encoding="utf-8"))
    assert "restore monitoring" in ticket["description"]


@pytest.mark.parametrize("case", [[], "x", None, {}, {"case_id": "X", "input": []}])
def test_a_case_that_is_not_an_object_is_a_tool_error_not_a_crash(case):
    with pytest.raises(ToolError, match="case_id"):
        runner.run_case(case)


def test_the_routing_prompt_names_every_specialist():
    """Asked for "names from the list", the model answered with rule codes such as IP4 and needed a second call."""
    from app.graph import ORCHESTRATOR_PROMPT
    from app.routing import SPECIALISTS
    assert all(f'"{name}"' in ORCHESTRATOR_PROMPT["route"] for name in SPECIALISTS)

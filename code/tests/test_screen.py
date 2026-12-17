"""The Streamlit screen: what it draws from a run's state, and the screen itself with the real pipeline and a fake model."""
import json
import time
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from app import runner, runs
from app.events import TASKS
from app.screen import view
from test_runs import FakeLLM

REAL_PACK = Path(__file__).resolve().parents[2]
SCREEN = Path(__file__).resolve().parents[1] / "streamlit_app.py"


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    """The real pack, a fake model, and every output in a temporary folder."""
    monkeypatch.setenv("DATA_DIR", str(REAL_PACK))
    for name in ("MOCK_DIR", "TRACE_DIR", "OUT_DIR"):
        monkeypatch.setattr(runner, name, tmp_path / name)
    monkeypatch.setattr(runner, "LOG_FILE", tmp_path / "app.log")
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM())
    st.cache_resource.clear()
    return tmp_path


def run(name="UC3-S01"):
    state = runs.RunState()
    runs.start(state, name, runs.case_files()[name])
    return finished(state)


def finished(state):
    deadline = time.time() + 15
    while state.snapshot()["status"] == "running":
        assert time.time() < deadline, "the run did not finish"
        time.sleep(0.02)
    return state.snapshot()


# --- what a run records for the screen ---

def test_the_run_id_is_known_from_the_start_and_is_the_trace_id(outputs):
    state = runs.RunState()
    run_id = state.begin("UC3-S01")
    assert run_id and state.snapshot()["run_id"] == run_id
    done = run()
    assert done["run_id"] == done["result"]["trace_id"]
    assert (outputs / "TRACE_DIR" / f"{done['run_id']}.json").is_file()


def test_a_run_records_when_it_started_and_finished(outputs):
    assert runs.RunState().snapshot()["started_at"] is None
    done = run()
    assert done["started_at"] <= done["finished_at"]


def test_the_log_has_every_task_event_and_model_call_of_the_run(outputs):
    done = run()
    lines = [line["message"] for line in done["logs"]]
    assert done["run_id"] in lines[0]
    for event in done["events"]:
        assert any(event["task_id"] in line and event["message"] in line for line in lines)
    assert sum("model call" in line for line in lines) == done["model_calls"]
    assert {line["level"] for line in done["logs"]} == {"info"}


def test_a_failed_run_ends_its_log_with_the_error(outputs, monkeypatch):
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(fail_on="change", error=RuntimeError("boom")))
    done = run()
    assert done["status"] == "failed" and done["finished_at"]
    assert done["logs"][-1]["level"] == "error" and "boom" in done["logs"][-1]["message"]


def test_the_log_keeps_only_its_own_run_and_this_apps_loggers(outputs):
    import logging
    first = run()
    logging.getLogger("app.llm").info("after the run")
    logging.getLogger("some.library").error("not ours")
    assert len(run("UC3-S02")["logs"]) > 0
    assert all("not ours" not in line["message"] and "after the run" not in line["message"] for line in first["logs"])


# --- the diagram ---

def nodes(snapshot):
    return {n["id"]: n for n in view.diagram(snapshot)["nodes"]}


def edges(snapshot):
    return {(e["from"], e["to"]): e for e in view.diagram(snapshot)["edges"]}


def test_the_diagram_has_every_task_between_a_start_and_an_end():
    drawn = nodes(runs.RunState().snapshot())
    assert set(drawn) == {"start", *TASKS, "end"}
    assert {i for i, n in drawn.items() if n["kind"] == "conditional"} == {"orchestrate"}
    assert (drawn["start"]["kind"], drawn["end"]["kind"], drawn["triage"]["kind"]) == ("start", "end", "node")
    assert drawn["change"]["code"] == "change_agent()"


def test_only_conditional_edges_are_labelled():
    drawn = edges(runs.RunState().snapshot())
    assert {to: e["label"] for (_, to), e in drawn.items() if e["conditional"]} == {
        "provider": "PROVIDER", "change": "CHANGE", "capacity": "CAPACITY", "decide": "NO_SPECIALIST"}
    assert all(e["label"] is None for e in drawn.values() if not e["conditional"])


def test_the_counts_match_the_diagram():
    drawn = view.diagram(runs.RunState().snapshot())
    assert view.counts() == {"Python file": "app/graph.py", "Nodes": len(drawn["nodes"]), "Edges": len(drawn["edges"]),
                             "Conditional routes": 4}


def test_a_finished_run_marks_the_route_it_took(outputs):
    done = run()      # UC3-S01 goes to the change specialist only
    drawn, lines = nodes(done), edges(done)
    assert {i for i, n in drawn.items() if n["status"] == "skipped"} == {"provider", "capacity"}
    assert drawn["start"]["status"] == drawn["end"]["status"] == drawn["change"]["status"] == "completed"
    assert lines["orchestrate", "change"]["status"] == lines["change", "decide"]["status"] == "completed"
    for skipped in (("orchestrate", "provider"), ("provider", "decide"), ("orchestrate", "decide")):
        assert lines[skipped]["status"] == "skipped"


def test_with_no_specialist_the_direct_route_is_the_one_taken(outputs):
    lines = edges(run("UC3-T09"))
    assert lines["orchestrate", "decide"]["status"] == "completed"
    assert lines["orchestrate", "change"]["status"] == "skipped"


def test_a_failure_stops_the_diagram_at_the_failed_node(outputs, monkeypatch):
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(fail_on="change", error=RuntimeError("boom")))
    done = run()
    drawn = nodes(done)
    assert [drawn[i]["status"] for i in ("change", "decide", "end")] == ["failed", "pending", "pending"]
    assert edges(done)["orchestrate", "change"]["status"] == "failed"


def test_model_text_is_escaped_in_the_decision():
    result = {"next_step": "Roll back", "summary": "<img src=x onerror=alert(1)>", "decision": "rollback",
              "reason_code": "DEPLOY_REGRESSION", "root_cause_ref": "DEP-1", "root_cause_service": "shop",
              "citations": ["IP4"], "needs_human": True, "case_id": "C", "trace_id": "t"}
    text = view.decision_html(result)
    assert "<img" not in text and "&lt;img" in text


def test_a_problem_is_shown_as_escaped_text():
    state = runs.RunState().snapshot()
    assert view.problem_html(state) == ""
    assert "<img" not in view.problem_html({**state, "error": "<img src=x>"})
    assert "<img" not in view.problem_html({**state, "warnings": ["![x](http://example.com) <img src=x>"]})


# --- the screen ---

def open_screen(case=None):
    screen = AppTest.from_file(str(SCREEN), default_timeout=30)
    if case:
        screen.query_params["case"] = case
    return screen.run()


def button(screen, key):
    return next(b for b in screen.button if b.key == key)


def html(screen):
    return "".join(element.proto.body for element in screen.get("html"))


def wait_for_run(screen):
    deadline = time.time() + 15
    while button(screen, "run").disabled:
        assert time.time() < deadline, "the run did not finish"
        time.sleep(0.1)
        screen.run()
    return screen


def test_the_first_screen_lists_every_case_and_opens_one(outputs):
    screen = open_screen()
    assert not screen.exception
    assert sum(b.key.startswith("open-") for b in screen.button) == 15
    button(screen, "open-UC3-S02").click().run()
    assert not screen.exception and screen.title[0].value == "Root cause of ALR-0143"
    assert screen.query_params["case"] == "UC3-S02"


def test_run_executes_the_agents_and_shows_the_decision(outputs):
    screen = open_screen("UC3-S01")
    button(screen, "run").click().run()
    assert not screen.exception
    wait_for_run(screen)
    assert "DEP-3037 on checkout-api" in html(screen)
    saved = json.loads((outputs / "OUT_DIR" / "UC3-S01.json").read_text(encoding="utf-8"))
    assert saved["root_cause_ref"] == "DEP-3037"


def test_a_setup_mistake_is_shown_in_words(outputs, monkeypatch):
    def no_key():
        raise runner.SetupError("GROQ_API_KEY is not set.")
    monkeypatch.setattr(runner, "make_llm", no_key)
    screen = open_screen("UC3-S01")
    button(screen, "run").click().run()
    wait_for_run(screen)
    assert "GROQ_API_KEY is not set" in html(screen)


def test_a_fallback_answer_is_shown_as_a_warning(outputs, monkeypatch):
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(fail_on="change", error=ValueError("no JSON")))
    screen = open_screen("UC3-S01")
    button(screen, "run").click().run()
    wait_for_run(screen)
    assert "the policy rules decided without it" in html(screen) and "no JSON" in html(screen)


def test_back_returns_to_the_list(outputs):
    screen = open_screen("UC3-S01")
    button(screen, "back").click().run()
    assert any(b.key == "open-UC3-S01" for b in screen.button)


def test_an_unknown_case_in_the_address_shows_the_list(outputs):
    screen = open_screen("../../.env")
    assert not screen.exception and any(b.key == "open-UC3-S01" for b in screen.button)


def test_the_key_itself_is_never_on_the_screen(outputs, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-value-not-a-key")
    assert "test-value-not-a-key" not in str(open_screen("UC3-S01").main)

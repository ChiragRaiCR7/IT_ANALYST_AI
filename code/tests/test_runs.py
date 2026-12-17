"""Task events, and runs started in the background as the screen starts them: the real pipeline with a fake model."""
import json
import threading
import time
from pathlib import Path

import pytest

from app import runner, runs
from app.events import TASKS
from app.graph import diagnose, workflow_edges
from app.tools import OpsTools

REAL_PACK = Path(__file__).resolve().parents[2]


class FakeLLM:
    """Valid answers; `gate` holds the first call until it is set, `error` is raised by the task named in `fail_on`."""

    def __init__(self, gate=None, fail_on=None, error=None):
        self.gate, self.fail_on, self.error = gate, fail_on, error

    def __call__(self, role, system, payload):
        if self.gate:
            assert self.gate.wait(10)
        if payload["task"] == self.fail_on:
            raise self.error
        if payload["task"] == "route":
            return {"specialists": []}
        return {"pick": (payload.get("eligible") or [{}])[0].get("key"), "summary": "Because of the evidence."}


def events_for(alert_id, llm=None):
    seen = []
    diagnose("T-1", alert_id, OpsTools(REAL_PACK), llm or FakeLLM(), seen.append)
    return seen


def test_the_graph_has_exactly_the_tasks_the_backend_runs():
    edges = workflow_edges()
    assert {e["from"] for e in edges} | {e["to"] for e in edges} == set(TASKS)
    assert {e["to"] for e in edges if e["conditional"]} == {"provider", "change", "capacity", "decide"}


@pytest.mark.parametrize("alert_id, ran", [
    ("ALR-0137", {"change"}), ("ALR-0144", {"capacity"}), ("ALR-0109", {"provider"}), ("ALR-0121", set())])
def test_each_task_runs_before_it_completes_and_the_rest_are_skipped(alert_id, ran):
    seen = events_for(alert_id)
    history = {t: [e["status"] for e in seen if e["task_id"] == t] for t in TASKS}
    for name in ("triage", "orchestrate", "decide", *ran):
        assert history[name] == ["running", "completed"]
    for name in {"provider", "change", "capacity"} - ran:
        assert history[name] == ["skipped"]
    order = [e["task_id"] for e in seen if e["status"] == "completed"]
    assert order == ["triage", "orchestrate", *ran, "decide"]


def test_messages_come_from_what_the_backend_found():
    said = {e["task_id"]: e["message"] for e in events_for("ALR-0137") if e["status"] == "completed"}
    assert "supported by timing: DEP-3037" in said["change"]
    assert said["decide"] == "Decision: rollback DEP-3037 (deploy regression)."
    assert all(len(m.splitlines()) == 1 for m in said.values())


def test_a_failing_task_is_reported_and_nothing_after_it_runs():
    seen = []
    with pytest.raises(RuntimeError):
        diagnose("T-1", "ALR-0137", OpsTools(REAL_PACK), FakeLLM(fail_on="change", error=RuntimeError("boom\nline 2")),
                 seen.append)
    assert (seen[-1]["task_id"], seen[-1]["status"], seen[-1]["message"]) == ("change", "failed", "RuntimeError: boom line 2")
    assert "decide" not in {e["task_id"] for e in seen}


class TwoSpecialists(FakeLLM):
    """Asks for two specialists. Both must be running at once to pass the barrier; `broken` then fails one of them."""

    def __init__(self, broken=None):
        super().__init__()
        self.both, self.broken = threading.Barrier(2), broken

    def __call__(self, role, system, payload):
        if payload["task"] == "route":
            return {"specialists": ["change", "capacity"]}
        if role == "specialist":
            self.both.wait(10)
            if payload["task"] == self.broken:
                raise RuntimeError("boom")
            time.sleep(0.2)
        return super().__call__(role, system, payload)


def test_specialists_run_at_the_same_time():
    seen = [(e["task_id"], e["status"]) for e in events_for("ALR-0137", TwoSpecialists())]
    assert seen.index(("decide", "running")) > max(seen.index(("change", "completed")), seen.index(("capacity", "completed")))


def test_when_one_parallel_specialist_fails_the_other_is_not_left_running():
    seen = []
    with pytest.raises(RuntimeError):
        diagnose("T-1", "ALR-0137", OpsTools(REAL_PACK), TwoSpecialists(broken="change"), seen.append)
    last = {e["task_id"]: e["status"] for e in seen}
    assert last["change"] == "failed" and last["capacity"] == "completed" and "decide" not in last


# --- runs in the background ---

@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(REAL_PACK))
    for name in ("MOCK_DIR", "TRACE_DIR", "OUT_DIR"):
        monkeypatch.setattr(runner, name, tmp_path / name)
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM())
    return runs.RunState()


def start(state, name="UC3-S01"):
    runs.start(state, name, runs.case_files()[name])


def finished(state):
    deadline = time.time() + 15
    while state.snapshot()["status"] == "running":
        assert time.time() < deadline, "the run did not finish"
        time.sleep(0.02)
    return state.snapshot()


def statuses(snapshot):
    return {task_id: task["status"] for task_id, task in snapshot["tasks"].items()}


def test_before_a_run_everything_is_pending(state):
    before = state.snapshot()
    assert before["status"] == "idle" and before["events"] == []
    assert set(statuses(before).values()) == {"pending"}


def test_start_runs_the_real_pipeline_and_writes_its_files(state, tmp_path):
    start(state)
    done = finished(state)
    assert done["status"] == "completed" and done["result"]["root_cause_ref"] == "DEP-3037"
    assert sorted(statuses(done).values()) == ["completed"] * 6 + ["skipped"] * 2
    assert json.loads((tmp_path / "OUT_DIR" / "UC3-S01.json").read_text(encoding="utf-8")) == done["result"]
    assert (tmp_path / "TRACE_DIR" / f"{done['result']['trace_id']}.json").is_file()
    assert "DEP-3037" in (tmp_path / "MOCK_DIR" / "ops_actions.jsonl").read_text(encoding="utf-8")


def test_a_run_can_be_watched_while_it_happens(state, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(gate=gate))
    start(state)
    try:
        deadline = time.time() + 10
        while statuses(state.snapshot())["orchestrate"] != "running":
            assert time.time() < deadline, "the orchestrator did not start"
            time.sleep(0.02)
        assert statuses(state.snapshot())["decide"] == "pending"
    finally:
        gate.set()
    assert finished(state)["status"] == "completed"


def test_many_starts_at_once_give_one_run(state, monkeypatch):
    gate, outcomes = threading.Event(), []
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(gate=gate))

    def attempt():
        try:
            start(state)
            outcomes.append("started")
        except runs.Busy:
            outcomes.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    gate.set()
    assert sorted(outcomes) == ["refused"] * 9 + ["started"]
    finished(state)


def test_a_failure_is_shown_on_its_task_and_the_case_can_be_started_again(state, monkeypatch):
    def no_key():
        raise runner.SetupError("GROQ_API_KEY is not set.")
    monkeypatch.setattr(runner, "make_llm", no_key)
    start(state)
    done = finished(state)
    assert done["status"] == "failed" and "GROQ_API_KEY" in done["error"]
    assert statuses(done)["intake"] == "failed" and list(statuses(done).values()).count("pending") == 7
    start(state)
    finished(state)


def test_an_unusable_model_is_a_warning_not_a_silent_success(state, monkeypatch):
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(fail_on="change", error=ValueError("no JSON")))
    start(state)
    done = finished(state)
    assert done["status"] == "completed" and "no JSON" in done["warnings"][0]


def test_every_case_is_listed_with_its_alert(state):
    cases = {c["id"]: c["about"] for c in runs.describe_cases()}
    assert len(cases) == 15 and cases["UC3-S01"] == "ALR-0137, checkout-api error_rate_pct"

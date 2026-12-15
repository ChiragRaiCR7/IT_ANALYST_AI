"""Task events and the dashboard server: a real HTTP server and the real pipeline, with a fake model."""
import http.client
import json
import threading
import time
from pathlib import Path

import pytest

from app import runner, server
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


def test_the_diagram_has_exactly_the_tasks_the_backend_runs():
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


# --- over HTTP ---

@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(REAL_PACK))
    for name in ("MOCK_DIR", "TRACE_DIR", "OUT_DIR"):
        monkeypatch.setattr(runner, name, tmp_path / name)
    monkeypatch.setattr(runner, "LOG_FILE", tmp_path / "app.log")
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM())
    running = server.DashboardServer(0)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield running
    running.shutdown()
    running.server_close()


def call(dashboard, method, path, body=None, headers=None):
    con = http.client.HTTPConnection("127.0.0.1", dashboard.server_port, timeout=10)
    con.request(method, path, body if body is None or isinstance(body, str) else json.dumps(body),
                headers if headers is not None else {"Content-Type": "application/json"})
    reply = con.getresponse()
    text = reply.read().decode()
    con.close()
    return reply.status, json.loads(text) if reply.headers.get_content_type() == "application/json" else text


def finished(dashboard):
    deadline = time.time() + 15
    while time.time() < deadline:
        state = call(dashboard, "GET", "/api/status")[1]
        if state["status"] not in ("running", "idle"):
            return state
        time.sleep(0.02)
    raise AssertionError("the run did not finish")


def test_before_a_run_everything_is_pending(dashboard):
    state = call(dashboard, "GET", "/api/status")[1]
    assert state["status"] == "idle" and state["events"] == []
    assert state["summary"] == {"total": 8, "pending": 8, "running": 0, "completed": 0, "failed": 0, "skipped": 0, "percent": 0}


def test_start_runs_the_real_pipeline_and_writes_its_files(dashboard, tmp_path):
    assert call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"}) == (202, {"started": "UC3-S01"})
    state = finished(dashboard)
    assert state["status"] == "completed" and state["result"]["root_cause_ref"] == "DEP-3037"
    assert state["summary"] == {"total": 8, "pending": 0, "running": 0, "completed": 6, "failed": 0, "skipped": 2, "percent": 100}
    assert json.loads((tmp_path / "OUT_DIR" / "UC3-S01.json").read_text(encoding="utf-8")) == state["result"]
    assert (tmp_path / "TRACE_DIR" / f"{state['result']['trace_id']}.json").is_file()
    assert "DEP-3037" in (tmp_path / "MOCK_DIR" / "ops_actions.jsonl").read_text(encoding="utf-8")


def test_a_second_start_and_a_reset_are_refused_while_running(dashboard, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(gate=gate))
    call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"})
    try:
        assert call(dashboard, "POST", "/api/start", {"case_id": "UC3-S02"})[0] == 409
        assert call(dashboard, "POST", "/api/reset", {})[0] == 409
        assert call(dashboard, "GET", "/api/status")[1]["case_id"] == "UC3-S01"
    finally:
        gate.set()
    assert finished(dashboard)["status"] == "completed"


def test_many_starts_at_once_give_one_run(dashboard, monkeypatch):
    gate, codes = threading.Event(), []
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(gate=gate))
    threads = [threading.Thread(target=lambda: codes.append(call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"})[0]))
               for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    gate.set()
    assert sorted(codes) == [202] + [409] * 9
    finished(dashboard)


def test_reset_clears_the_view_but_no_files(dashboard, tmp_path):
    call(dashboard, "POST", "/api/start", {"case_id": "UC3-S05"})
    finished(dashboard)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert call(dashboard, "POST", "/api/reset", {})[0] == 200
    state = call(dashboard, "GET", "/api/status")[1]
    assert (state["status"], state["summary"]["pending"], state["result"]) == ("idle", 8, None)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before and before


def test_a_failure_is_shown_on_its_task_and_later_tasks_stay_pending(dashboard, monkeypatch):
    def no_key():
        raise runner.SetupError("GROQ_API_KEY is not set.")
    monkeypatch.setattr(runner, "make_llm", no_key)
    call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"})
    state = finished(dashboard)
    assert state["status"] == "failed" and "GROQ_API_KEY" in state["error"]
    assert state["tasks"]["intake"]["status"] == "failed"
    assert state["summary"]["pending"] == 7 and state["summary"]["percent"] == 0
    assert call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"})[0] == 202      # a failed run can be started again
    finished(dashboard)


def test_an_unusable_model_is_a_warning_not_a_silent_success(dashboard, monkeypatch):
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(fail_on="change", error=ValueError("no JSON")))
    call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"})
    state = finished(dashboard)
    assert state["status"] == "completed" and "no JSON" in state["warnings"][0]


def test_the_event_stream_sends_the_state_and_then_each_change(dashboard, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM(gate=gate))
    con = http.client.HTTPConnection("127.0.0.1", dashboard.server_port, timeout=10)
    con.request("GET", "/api/events")
    stream = con.getresponse()

    def next_state():
        while True:
            line = stream.readline().decode()
            if line.startswith("data: "):
                return json.loads(line[6:])

    assert stream.headers.get_content_type() == "text/event-stream" and next_state()["status"] == "idle"
    call(dashboard, "POST", "/api/start", {"case_id": "UC3-S01"})
    while (state := next_state())["tasks"]["orchestrate"]["status"] != "running":
        pass
    assert state["tasks"]["decide"]["status"] == "pending"
    gate.set()
    while (state := next_state())["status"] == "running":
        pass
    assert state["status"] == "completed"
    con.close()


@pytest.mark.parametrize("name", ["nope", "../../samples/UC3-S01", None, 5])
def test_only_listed_cases_can_be_started(dashboard, name):
    assert call(dashboard, "POST", "/api/start", {"case_id": name})[0] == 404


@pytest.mark.parametrize("body, headers, status", [
    ("case_id=UC3-S01", {"Content-Type": "application/x-www-form-urlencoded"}, 415),
    ('{"case_id": "UC3-S01"}', {"Content-Type": "text/plain"}, 415),
    ("{bad", {"Content-Type": "application/json"}, 400),
    ("{}", {"Content-Type": "application/json", "Host": "evil.example"}, 403),
])
def test_requests_from_elsewhere_or_malformed_are_refused(dashboard, body, headers, status):
    assert call(dashboard, "POST", "/api/start", body, headers)[0] == status
    assert call(dashboard, "GET", "/api/status")[1]["status"] == "idle"


def test_pages_are_served_and_nothing_else(dashboard):
    for path in ("/", "/style.css", "/app.js"):
        assert call(dashboard, "GET", path)[0] == 200
    for path in ("/../.env", "/.env", "/api/nope", "/app/server.py"):
        assert call(dashboard, "GET", path)[0] == 404


def test_every_case_is_listed_with_its_alert(dashboard):
    cases = {c["id"]: c["about"] for c in call(dashboard, "GET", "/api/workflow")[1]["cases"]}
    assert len(cases) == 15 and cases["UC3-S01"] == "ALR-0137, checkout-api error_rate_pct"


def test_two_servers_cannot_share_a_port(dashboard):
    with pytest.raises(OSError):
        server.DashboardServer(dashboard.server_port)

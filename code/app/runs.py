"""Starts real runs through runner.run_case in a thread and keeps what each has done so far, for the Streamlit screen."""
import copy
import json
import logging
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app import runner
from app.events import ACCOUNT_ID, TASKS, one_line
from app.graph import new_run_id
from app.llm import model_for
from app.tools import OpsTools, ToolError

log = logging.getLogger(__name__)
RUN_LOGGERS = ("app", "httpx", "groq")      # our own lines, each request to Groq, and the SDK's retries


class Busy(RuntimeError):
    """A run is in progress, so another cannot be started."""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class RunState:
    """What the current run has done so far. Only task events from the backend change a task's status."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = self._empty("idle")

    @staticmethod
    def _empty(status: str, case_id: str | None = None, run_id: str | None = None) -> dict:
        return {"status": status, "case_id": case_id, "run_id": run_id, "started_at": now() if run_id else None,
                "finished_at": None, "error": None, "warnings": [], "result": None, "model_calls": None,
                "tasks": {t: {"status": "pending", "message": None, "started_at": None, "finished_at": None} for t in TASKS},
                "events": [], "logs": []}

    def begin(self, case_id: str) -> str:
        """Start a new run and return its ID, which becomes the result's trace_id."""
        run_id = new_run_id()
        with self._lock:
            if self._data["status"] == "running":
                raise Busy(f"{self._data['case_id']} is still running")
            self._data = self._empty("running", case_id, run_id)
        return run_id

    def on_event(self, event: dict) -> None:
        with self._lock:
            task = self._data["tasks"][event["task_id"]]
            task.update(status=event["status"], message=event["message"])
            if event["status"] == "running":
                task["started_at"] = event["timestamp"]
            else:
                task["finished_at"] = event["timestamp"]
            self._data["events"].append(event)

    def on_log(self, line: dict) -> None:
        with self._lock:
            self._data["logs"].append(line)

    def finish(self, **outcome) -> None:
        with self._lock:
            self._data.update(outcome, finished_at=now())

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)


class RunLog(logging.Handler):
    """Copies the log lines written during one run into its state."""

    def __init__(self, state: RunState):
        super().__init__(logging.INFO)
        self.state = state

    def emit(self, record: logging.LogRecord) -> None:
        time = datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds")
        self.state.on_log({"time": time, "level": record.levelname.lower(),
                           "message": ACCOUNT_ID.sub("org_[hidden]", record.getMessage())})


@contextmanager
def captured_logs(state: RunState):
    """Only one run happens at a time, so every line these loggers write meanwhile belongs to it."""
    handler = RunLog(state)
    loggers = [logging.getLogger(name) for name in RUN_LOGGERS]
    for logger in loggers:
        if not logger.isEnabledFor(logging.INFO):
            logger.setLevel(logging.INFO)
        logger.addHandler(handler)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeHandler(handler)


def case_files() -> dict[str, Path]:
    """Cases the screen may run, by name. The page address holds a name from this list, never a path."""
    folders = (runner.data_dir() / "samples", runner.CODE_DIR / "tests" / "cases")
    return {path.stem: path for folder in folders for path in sorted(folder.glob("*.json"))}


def describe_cases() -> list[dict]:
    cases = []
    for name, path in case_files().items():
        alert = None
        try:
            _, alert_id = runner.read_case(json.loads(path.read_text(encoding="utf-8")))
            alert = OpsTools(runner.data_dir()).get_alert(alert_id)
            about = f"{alert_id}, {alert['service']} {alert['metric']}"
        except (ToolError, OSError, json.JSONDecodeError) as error:
            about = one_line(error)      # still listed: running it shows the same problem on the graph
        cases.append({"id": name, "about": about, "alert": alert})
    return cases


def execute(state: RunState, name: str, path: Path, run_id: str) -> None:
    """The worker thread: one real run, the same one `python -m app run` makes."""
    with captured_logs(state):
        log.info("Starting app/graph.py for %s (run %s)", name, run_id)
        log.info("Models: orchestrator %s, specialists %s", model_for("orchestrator"), model_for("specialist"))
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
            result = runner.run_case(case, out=runner.OUT_DIR / f"{name}.json", on_event=state.on_event, run_id=run_id)
            trace = json.loads((runner.TRACE_DIR / f"{result['trace_id']}.json").read_text(encoding="utf-8"))
            log.info("Run finished: %s -> %s (%s)", name, result["decision"], result["reason_code"])
            outcome = {"status": "completed", "result": result, "warnings": trace["errors"],
                       "model_calls": len(trace["model_calls"])}
        except Exception as error:      # the run is over either way; the screen must be told why
            log.exception("Run failed: %s (%s)", name, one_line(error))
            outcome = {"status": "failed", "error": one_line(error)}
    state.finish(**outcome)


def start(state: RunState, name: str, path: Path) -> None:
    run_id = state.begin(name)       # raises Busy, so two runs never overlap
    threading.Thread(target=execute, args=(state, name, path, run_id), name=f"run-{name}", daemon=True).start()

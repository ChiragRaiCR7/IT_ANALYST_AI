"""The dashboard's backend: starts real runs through runner.run_case and streams their task events to the browser.

Standard library only, for one person on this computer: it listens on 127.0.0.1 and has no login.
"""
import copy
import json
import logging
import os
import threading
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from app import runner
from app.events import TASKS, one_line
from app.graph import workflow_edges
from app.llm import model_for
from app.tools import OpsTools, ToolError

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent / "web"
PAGES = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"), "/app.js": ("app.js", "text/javascript")}
LOG_LINES = 400
KEEP_ALIVE_SECONDS = 15
MAX_BODY_BYTES = 10_000


class Busy(RuntimeError):
    """A run is in progress, so it cannot be started again or reset."""


class RunState:
    """What the current run has done so far. Only task events from the backend change a task's status."""

    def __init__(self):
        self._changed = threading.Condition()
        self._version = 0
        self._data = self._empty("idle")

    @staticmethod
    def _empty(status: str, case_id: str | None = None) -> dict:
        return {"status": status, "case_id": case_id, "error": None, "warnings": [], "result": None, "model_calls": None,
                "tasks": {t: {"status": "pending", "message": None, "started_at": None, "finished_at": None} for t in TASKS},
                "events": []}

    def _publish(self) -> None:
        self._version += 1
        self._changed.notify_all()

    def begin(self, case_id: str) -> None:
        with self._changed:
            if self._data["status"] == "running":
                raise Busy(f"{self._data['case_id']} is still running")
            self._data = self._empty("running", case_id)
            self._publish()

    def reset(self) -> None:
        """Clears what is shown. Files on disk are not touched."""
        with self._changed:
            if self._data["status"] == "running":
                raise Busy(f"{self._data['case_id']} is still running")
            self._data = self._empty("idle")
            self._publish()

    def on_event(self, event: dict) -> None:
        with self._changed:
            task = self._data["tasks"][event["task_id"]]
            task.update(status=event["status"], message=event["message"])
            if event["status"] == "running":
                task["started_at"] = event["timestamp"]
            else:
                task["finished_at"] = event["timestamp"]
            self._data["events"].append(event)
            self._publish()

    def finish(self, **outcome) -> None:
        with self._changed:
            self._data.update(outcome)
            self._publish()

    def snapshot(self) -> dict:
        with self._changed:
            return self._snapshot()

    def wait_newer(self, seen: int, timeout: float) -> dict | None:
        """The state as soon as it differs from version `seen`, or None after `timeout` seconds."""
        with self._changed:
            if self._changed.wait_for(lambda: self._version != seen, timeout):
                return self._snapshot()
            return None

    def _snapshot(self) -> dict:
        counts = {s: 0 for s in ("pending", "running", "completed", "failed", "skipped")}
        for task in self._data["tasks"].values():
            counts[task["status"]] += 1
        needed = len(TASKS) - counts["skipped"]      # a specialist this alert does not need is not missing work
        summary = {"total": len(TASKS), **counts, "percent": round(100 * counts["completed"] / needed)}
        return {"version": self._version, "summary": summary, **copy.deepcopy(self._data)}


def case_files() -> dict[str, Path]:
    """Cases the dashboard may run, by name. The browser sends a name from this list, never a path."""
    folders = (runner.data_dir() / "samples", runner.CODE_DIR / "tests" / "cases")
    return {path.stem: path for folder in folders for path in sorted(folder.glob("*.json"))}


def describe_cases() -> list[dict]:
    cases = []
    for name, path in case_files().items():
        about = ""
        try:
            _, alert_id = runner.read_case(json.loads(path.read_text(encoding="utf-8")))
            alert = OpsTools(runner.data_dir()).get_alert(alert_id)
            about = f"{alert_id}, {alert['service']} {alert['metric']}"
        except (ToolError, OSError, json.JSONDecodeError) as error:
            about = one_line(error)      # still listed: running it shows the same problem on the diagram
        cases.append({"id": name, "about": about})
    return cases


def describe_workflow() -> dict:
    tasks = [{"id": task_id, "name": task["name"], "about": task["about"],
              "model": model_for(task["role"]) if task["role"] else None} for task_id, task in TASKS.items()]
    return {"tasks": tasks, "edges": workflow_edges(), "cases": describe_cases()}


def execute(state: RunState, name: str, path: Path) -> None:
    """The worker thread: one real run, the same one `python -m app run` makes."""
    log.info("run started from the dashboard: %s", name)
    try:
        case = json.loads(path.read_text(encoding="utf-8"))
        result = runner.run_case(case, out=runner.OUT_DIR / f"{name}.json", on_event=state.on_event)
        trace = json.loads((runner.TRACE_DIR / f"{result['trace_id']}.json").read_text(encoding="utf-8"))
        state.finish(status="completed", result=result, warnings=trace["errors"], model_calls=len(trace["model_calls"]))
        log.info("run finished: %s -> %s (%s)", name, result["decision"], result["reason_code"])
    except Exception as error:      # the run is over either way; the dashboard must be told why
        log.exception("run failed: %s", name)
        state.finish(status="failed", error=one_line(error))


def start(state: RunState, name: str, path: Path) -> None:
    state.begin(name)       # raises Busy, so two runs never overlap
    threading.Thread(target=execute, args=(state, name, path), name=f"run-{name}", daemon=True).start()


def read_log() -> str:
    if not runner.LOG_FILE.is_file():
        return ""
    with open(runner.LOG_FILE, encoding="utf-8", errors="replace") as file:
        return "".join(deque(file, LOG_LINES))


class Handler(BaseHTTPRequestHandler):
    server: "DashboardServer"

    def do_GET(self) -> None:
        if not self._is_local():
            return
        path = urlsplit(self.path).path
        if path in PAGES:
            name, kind = PAGES[path]
            self._send(HTTPStatus.OK, (WEB_DIR / name).read_bytes(), kind)
        elif path == "/api/workflow":
            self._json(HTTPStatus.OK, describe_workflow())
        elif path == "/api/status":
            self._json(HTTPStatus.OK, self.server.state.snapshot())
        elif path == "/api/events":
            self._stream()
        elif path == "/api/logs":
            self._send(HTTPStatus.OK, read_log().encode(), "text/plain")
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length") or "0"
        if not length.isdecimal() or int(length) > MAX_BODY_BYTES:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "The request body is too large"})
        raw = self.rfile.read(int(length))      # read it before refusing anything, or the browser may never see the reply
        if not self._is_local():
            return
        # Another website can make a browser post a plain form here, but not JSON without permission we never give.
        if self.headers.get_content_type() != "application/json":
            return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Send application/json"})
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "The request body is not valid JSON"})
        try:
            if self.path == "/api/start":
                name = body.get("case_id") if isinstance(body, dict) else None
                path = case_files().get(name) if isinstance(name, str) else None
                if path is None:
                    return self._json(HTTPStatus.NOT_FOUND, {"error": f"Unknown case: {name}"})
                start(self.server.state, name, path)
                self._json(HTTPStatus.ACCEPTED, {"started": name})
            elif self.path == "/api/reset":
                self.server.state.reset()
                self._json(HTTPStatus.OK, {"reset": True})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
        except Busy as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})

    def _is_local(self) -> bool:
        """Refuse other host names, so a website cannot reach this server by pointing its own name at 127.0.0.1."""
        if urlsplit(f"//{self.headers.get('Host', '')}").hostname in ("127.0.0.1", "localhost"):
            return True
        self._json(HTTPStatus.FORBIDDEN, {"error": "This dashboard only answers on localhost"})
        return False

    def _stream(self) -> None:
        """Server-sent events. Each message is the whole state, so a browser that reconnects is right at once."""
        self._head(HTTPStatus.OK, "text/event-stream")
        self.end_headers()
        seen = -1
        try:
            while True:
                state = self.server.state.wait_newer(seen, KEEP_ALIVE_SECONDS)
                if state is None:
                    self.wfile.write(b": still here\n\n")
                else:
                    seen = state["version"]
                    self.wfile.write(f"data: {json.dumps(state, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
        except ConnectionError:
            pass     # the browser tab was closed

    def _json(self, status: HTTPStatus, body: dict) -> None:
        self._send(status, json.dumps(body, ensure_ascii=False).encode(), "application/json")

    def _send(self, status: HTTPStatus, body: bytes, kind: str) -> None:
        self._head(status, f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _head(self, status: HTTPStatus, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")

    def log_message(self, format: str, *args) -> None:
        log.debug(format, *args)     # the log is for runs, not for page loads


class DashboardServer(ThreadingHTTPServer):
    # On Windows this option would let two servers share one port, and then two runs could overlap.
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int):
        self.state = RunState()
        super().__init__(("127.0.0.1", port), Handler)


def serve(port: int) -> None:
    with DashboardServer(port) as server:
        print(f"Dashboard: http://127.0.0.1:{server.server_port}  (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")

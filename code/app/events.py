"""Task events, emitted by the code that does the work. The log and the dashboard both read them; nothing else makes them up."""
import logging
import re
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime

log = logging.getLogger(__name__)
MAX_ERROR_CHARS = 300
ACCOUNT_ID = re.compile(r"\borg_\w+")      # Groq names the caller's account in its error text

# Every task one run can execute, in order. "intake" and "save" are in runner.run_case; the rest are the LangGraph nodes.
TASKS = {
    "intake": {"name": "Check the case", "role": None,
               "about": "Reads the case, opens the data pack and checks that a model key is set."},
    "triage": {"name": "Triage the alert", "role": None,
               "about": "Measures the alert: enough metrics, provider incidents, recent changes, memory and load."},
    "orchestrate": {"name": "Plan the investigation", "role": "orchestrator",
                    "about": "The orchestrator model chooses specialists; the policy adds any the evidence requires."},
    "provider": {"name": "Provider specialist", "role": "specialist",
                 "about": "Checks for outside provider incidents that overlap the hour before the alert."},
    "change": {"name": "Change specialist", "role": "specialist",
               "about": "Tests each deployment and config change from the last hour against the timing rules."},
    "capacity": {"name": "Capacity specialist", "role": "specialist",
                 "about": "Looks for a memory leak or a service saturated by traffic."},
    "decide": {"name": "Decide cause and fix", "role": "orchestrator",
               "about": "The policy lists the causes it allows; the orchestrator model picks one and writes the summary."},
    "save": {"name": "Save the decision", "role": None,
             "about": "Writes the result and trace, opens the ticket and records the action in mock_system."},
}

OnEvent = Callable[[dict], None] | None


def emit(on_event: OnEvent, task_id: str, status: str, message: str) -> None:
    log.log(logging.ERROR if status == "failed" else logging.INFO, "%-11s %-9s %s", task_id, status, message)
    if on_event:
        on_event({"task_id": task_id, "task_name": TASKS[task_id]["name"], "status": status, "message": message,
                  "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds")})


def one_line(error: Exception) -> str:
    """An error as one short line that is safe to log, save in a trace and show."""
    text = " ".join(f"{type(error).__name__}: {error}".split())
    return ACCOUNT_ID.sub("org_[hidden]", text)[:MAX_ERROR_CHARS]


@contextmanager
def task(task_id: str, on_event: OnEvent):
    """Report a task as running, then as completed with report["message"], or as failed. The error is always passed on."""
    report = {"message": f"{TASKS[task_id]['name']} finished."}
    emit(on_event, task_id, "running", TASKS[task_id]["about"])
    try:
        yield report
    except Exception as error:
        emit(on_event, task_id, "failed", one_line(error))
        raise
    emit(on_event, task_id, "completed", report["message"])


def observed(task_id: str, work: Callable[[dict], dict], describe: Callable[[dict, dict], str], on_event: OnEvent):
    """A graph node that reports itself. describe(state, update) words the message from what the node returned."""
    def node(state):
        with task(task_id, on_event) as report:
            update = work(state)
            report["message"] = describe(state, update)
        return update
    return node

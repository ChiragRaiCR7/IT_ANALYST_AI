"""What the Streamlit screen draws, worked out from a run's state. Plain Python, so it is tested without a browser."""
from datetime import datetime
from functools import cache
from html import escape

from app import agents, graph, runner
from app.events import TASKS

GRAPH_FILE = "app/graph.py"
CODE = {"intake": runner.read_case, "triage": graph.triage, "orchestrate": graph.orchestrate,
        "provider": agents.provider_agent, "change": agents.change_agent, "capacity": agents.capacity_agent,
        "decide": graph.decide, "save": runner.write_mock}
NO_SPECIALIST = "NO_SPECIALIST"


@cache
def all_edges() -> tuple[dict, ...]:
    """The compiled graph's edges, plus the start and end markers the diagram adds."""
    return ({"from": "start", "to": "intake", "conditional": False}, *graph.workflow_edges(),
            {"from": "save", "to": "end", "conditional": False})


def counts() -> dict:
    edges = all_edges()
    return {"Python file": GRAPH_FILE, "Nodes": len(TASKS) + 2, "Edges": len(edges),
            "Conditional routes": sum(e["conditional"] for e in edges)}


def seconds(started: str | None, finished: str | None) -> float | None:
    if not started:
        return None
    end = datetime.fromisoformat(finished) if finished else datetime.now().astimezone()
    return max(0.0, (end - datetime.fromisoformat(started)).total_seconds())


def diagram(snapshot: dict) -> dict:
    tasks = snapshot["tasks"]
    status = {task_id: task["status"] for task_id, task in tasks.items()}
    status["start"] = "completed" if snapshot["run_id"] else "pending"
    status["end"] = "completed" if snapshot["status"] == "completed" else "pending"
    edges = all_edges()
    branching = {e["from"] for e in edges if e["conditional"]}

    def node(task_id: str) -> dict:
        task = tasks[task_id]
        return {"id": task_id, "kind": "conditional" if task_id in branching else "node", "name": TASKS[task_id]["name"],
                "code": f"{CODE[task_id].__name__}()", "about": TASKS[task_id]["about"], "status": status[task_id],
                "seconds": seconds(task["started_at"], task["finished_at"])}

    def marker(node_id: str) -> dict:
        return {"id": node_id, "kind": node_id, "name": node_id.title(), "code": None, "about": None,
                "status": status[node_id], "seconds": None}

    return {"nodes": [marker("start"), *map(node, TASKS), marker("end")],
            "edges": [{**e, "label": edge_label(e), "status": edge_status(e, edges, status)} for e in edges]}


def edge_label(edge: dict) -> str | None:
    """What route_specialists returned to send the run this way."""
    if not edge["conditional"]:
        return None
    return NO_SPECIALIST if edge["to"] == "decide" else edge["to"].upper()


def edge_status(edge: dict, edges, status: dict) -> str:
    source, target = status[edge["from"]], status[edge["to"]]
    if "skipped" in (source, target):
        return "skipped"
    if edge["conditional"] and edge["to"] == "decide":      # taken only when no specialist was
        others = [status[e["to"]] for e in edges if e["conditional"] and e["to"] != "decide"]
        if any(s != "pending" and s != "skipped" for s in others):
            return "skipped"
    return target if source == "completed" else "pending"


def counts_html() -> str:
    cards = "".join(f"<div><dt>{escape(name)}</dt><dd>{escape(str(value))}</dd></div>" for name, value in counts().items())
    return f'<dl class="counts">{cards}</dl>'


def problem_html(snapshot: dict) -> str:
    """Why the run stopped, or which model answers it went without. Escaped: these lines can quote a model."""
    if snapshot["error"]:
        kind, lines = "error", ["The run stopped.", snapshot["error"]]
    elif snapshot["warnings"]:
        kind, lines = "warning", ["The model's answer could not be used for part of this run, so the policy rules decided "
                                  "without it.", *snapshot["warnings"]]
    else:
        return ""
    return f'<div class="problem {kind}" role="alert">{"".join(f"<p>{escape(line)}</p>" for line in lines)}</div>'


def decision_html(result: dict) -> str:
    """Escaped, because the summary is written by a model."""
    cause = " on ".join(filter(None, (result["root_cause_ref"], result["root_cause_service"]))) or "Not established"
    rows = {
        "Decision": f"{result['decision']} ({result['reason_code']})",
        "Cause": cause,
        "Based on": ", ".join(result["citations"]),
        "Approval": "The on-call engineer must approve this action" if result["needs_human"] else "Not needed",
        "Ticket": f"INC-{result['case_id']} in mock_system/itsm_incidents.jsonl",
        "Trace": f"code/traces/{result['trace_id']}.json",
    }
    facts = "".join(f"<div><dt>{name}</dt><dd>{escape(value)}</dd></div>" for name, value in rows.items())
    return (f'<section class="decision"><h2>Decision</h2><p class="next">{escape(result["next_step"])}</p>'
            f'<p>{escape(result.get("summary") or "")}</p><dl>{facts}</dl></section>')


def case_html(case: dict) -> str:
    alert = case["alert"]
    if not alert:
        return f'<div class="case"><strong>{escape(case["id"])}</strong><span>{escape(case["about"])}</span></div>'
    fired = datetime.fromisoformat(alert["fired_at"]).strftime("%d %b %Y, %H:%M")
    return (f'<div class="case"><strong>{escape(case["id"])}</strong><span>{escape(alert["alert_id"])}</span>'
            f'<span>{escape(alert["service"])}</span><code>{escape(alert["metric"])}</code>'
            f'<span>{escape(alert["severity"])}</span><span>{fired}</span></div>')

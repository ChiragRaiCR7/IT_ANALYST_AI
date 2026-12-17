"""Run one case end to end, score it, and write its records to the mock system."""
import json
import os
from pathlib import Path

from jsonschema import Draft202012Validator

from app.events import OnEvent, task
from app.graph import diagnose
from app.llm import GroqLLM
from app.tools import OpsTools, ToolError

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent
MOCK_DIR = REPO_DIR / "mock_system"   # COMMON.md: the mock system lives at the root of the repository
TRACE_DIR = CODE_DIR / "traces"
OUT_DIR = CODE_DIR / "out"
LOG_FILE = CODE_DIR / "logs" / "app.log"


class SetupError(RuntimeError):
    """The machine is set up wrongly (missing key, wrong model name); retrying cannot help."""


class ResultError(ValueError):
    """The result does not match schema/result.schema.json, so nothing is saved."""


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", REPO_DIR))


def validate_result(result: dict, pack: Path | None = None) -> None:
    """Check the result against the pack's schema; raise ResultError naming every field that is wrong."""
    schema = json.loads(((pack or data_dir()) / "schema" / "result.schema.json").read_text(encoding="utf-8"))
    problems = sorted(f"{'.'.join(map(str, e.absolute_path)) or 'result'}: {e.message}"
                      for e in Draft202012Validator(schema).iter_errors(result))
    if problems:
        raise ResultError("The result does not match schema/result.schema.json: " + "; ".join(problems))


def make_llm() -> GroqLLM:
    if not os.environ.get("GROQ_API_KEY"):
        raise SetupError("GROQ_API_KEY is not set. Add it to code/.env (see .env.example).")
    return GroqLLM()


def read_case(case) -> tuple[str, str]:
    """(case_id, alert_id) from a case file's content."""
    inputs = case.get("input") if isinstance(case, dict) else None
    alert_id = inputs.get("alert_id") if isinstance(inputs, dict) else None
    if not (isinstance(case, dict) and case.get("case_id") and isinstance(alert_id, str)):
        raise ToolError("A case file needs a case_id and input.alert_id")
    return case["case_id"], alert_id


def run_case(case: dict, auto_approve: bool = False, out: Path | None = None, on_event: OnEvent = None,
             run_id: str | None = None) -> dict:
    """Run one case, save its records and, if out is given, the result file. on_event receives each task event.
    run_id becomes the result's trace_id; a new one is made if it is not given.

    Part A has no approval step, so auto_approve changes nothing.
    """
    with task("intake", on_event) as report:
        case_id, alert_id = read_case(case)
        tools, llm = OpsTools(data_dir()), make_llm()
        report["message"] = f"{case_id} accepted: investigate alert {alert_id}."
    final = diagnose(case_id, alert_id, tools, llm, on_event, run_id)
    with task("save", on_event) as report:
        result = final["result"]
        validate_result(result)       # checked before anything is written
        write_trace(final)
        if out:
            write_result(out, result)
        write_mock(MOCK_DIR, result, final["alert"])
        action = "the action waits for approval" if result["needs_human"] else "the action is recorded"
        report["message"] = f"Opened ticket INC-{case_id}; {action}."
    return result


def write_result(out: Path, result: dict) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")


def action_status(result: dict) -> str:
    return "pending_approval" if result["needs_human"] else "recorded"


def write_trace(final: dict) -> None:
    """The whole graph state for the run, named by the trace_id in the result."""
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    path = TRACE_DIR / f"{final['result']['trace_id']}.json"
    path.write_text(json.dumps(final, indent=2, ensure_ascii=False), encoding="utf-8")


def _upsert(path: Path, record: dict) -> None:
    """One record per case: running a case again replaces its record instead of adding a duplicate."""
    kept = []
    if path.is_file():
        kept = [r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())
                if r["case_id"] != record["case_id"]]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in [*kept, record]),
                    encoding="utf-8", newline="\n")


def write_mock(mock_dir: Path, result: dict, alert: dict) -> None:
    """Open the ticket and record the action. Called only once the decision is final."""
    mock_dir.mkdir(parents=True, exist_ok=True)
    case_id = result["case_id"]
    common = {"case_id": case_id, "reason_code": result["reason_code"], "trace_id": result["trace_id"]}
    _upsert(mock_dir / "itsm_incidents.jsonl", {
        "ticket_id": f"INC-{case_id}", **common,
        "alert_id": alert["alert_id"], "service": alert["service"], "priority": alert["severity"],
        "title": f"{alert['alert_id']}: {result['reason_code']} on {result['root_cause_service'] or alert['service']}",
        "description": result.get("summary") or result.get("next_step", ""), "next_step": result.get("next_step", ""),
        "decision": result["decision"],
        "root_cause_service": result["root_cause_service"], "root_cause_ref": result["root_cause_ref"],
        "citations": result["citations"], "needs_human": result["needs_human"], "status": "open",
    })
    _upsert(mock_dir / "ops_actions.jsonl", {
        "action_id": f"ACT-{case_id}", **common,
        "action": result["decision"], "target": result["fix_target"],
        "service": result["root_cause_service"] or alert["service"],
        "requires_approval": result["needs_human"], "approved_by": None,
        "status": action_status(result),
    })


def _numbers(value) -> set:
    if isinstance(value, bool):
        return set()
    if isinstance(value, (int, float)):
        return {value}
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return set().union(*map(_numbers, items)) if items else set()


def score_case(result: dict, expected: dict) -> float:
    """Fraction of the scored fields that match: decision, reason_code, amount, key_numbers (if any),
    must_cite and needs_human."""
    codes = expected["reason_code"]
    checks = [
        result["decision"] == expected["decision"],
        result["reason_code"] in (codes if isinstance(codes, list) else [codes]),
        result["amount"] == expected["amount"] if expected["amount"] is None
        else result["amount"] is not None and abs(result["amount"] - expected["amount"]) < 0.01,
        set(expected["must_cite"]) <= set(result["citations"]),
        result["needs_human"] == expected["needs_human"],
    ]
    if expected.get("key_numbers"):
        checks.append(set(expected["key_numbers"]) <= _numbers(result))
    return sum(checks) / len(checks)

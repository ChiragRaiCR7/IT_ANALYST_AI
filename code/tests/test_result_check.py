"""The result is checked against the pack's schema before anything is saved."""
import sys
from pathlib import Path

import pytest

import app.__main__ as cli
from app import runner

REAL_PACK = Path(__file__).resolve().parents[2]
GOOD = {
    "case_id": "C-1", "decision": "rollback", "reason_code": "DEPLOY_REGRESSION", "amount": None,
    "citations": ["ALR-0137", "DEP-3037"], "needs_human": True, "trace_id": "t-1",
    "root_cause_service": "checkout-api", "root_cause_ref": "DEP-3037", "fix_target": "DEP-3037", "timeline": [],
}
CASE = {"case_id": "C-1", "input": {"alert_id": "ALR-0137"}}


class FakeLLM:
    def __call__(self, role, system, payload):
        return {}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(REAL_PACK))
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM())
    monkeypatch.setattr(runner, "MOCK_DIR", tmp_path / "mock_system")
    monkeypatch.setattr(runner, "TRACE_DIR", tmp_path / "traces")
    monkeypatch.setattr(runner, "OUT_DIR", tmp_path / "eval_out")
    monkeypatch.setattr(runner, "LOG_FILE", tmp_path / "logs" / "app.log")
    return tmp_path


def broken_run(monkeypatch, result):
    final = {"result": result, "alert": {"alert_id": "ALR-0137", "service": "checkout-api", "severity": "P1"},
             "model_calls": [], "errors": []}
    monkeypatch.setattr(runner, "diagnose", lambda *args, **kwargs: final)


def test_a_result_that_matches_the_schema_passes():
    assert runner.validate_result(GOOD, REAL_PACK) is None


@pytest.mark.parametrize("field, value", [
    ("decision", "reboot"),
    ("reason_code", "BECAUSE"),
    ("needs_human", "yes"),
    ("citations", "ALR-0137"),
])
def test_a_result_with_a_wrong_field_is_rejected_and_the_field_is_named(field, value):
    with pytest.raises(runner.ResultError, match=field):
        runner.validate_result({**GOOD, field: value}, REAL_PACK)


def test_a_result_with_a_missing_field_is_rejected():
    without = {k: v for k, v in GOOD.items() if k != "trace_id"}
    with pytest.raises(runner.ResultError, match="trace_id"):
        runner.validate_result(without, REAL_PACK)


def test_nothing_is_saved_when_the_result_is_invalid(sandbox, monkeypatch):
    broken_run(monkeypatch, {**GOOD, "decision": "reboot"})
    with pytest.raises(runner.ResultError):
        runner.run_case(CASE, out=sandbox / "result.json")
    assert not (sandbox / "mock_system").exists()
    assert not (sandbox / "traces").exists()
    assert not (sandbox / "result.json").exists()


def test_the_command_line_reports_an_invalid_result_in_one_line(sandbox, monkeypatch, capsys):
    broken_run(monkeypatch, {**GOOD, "decision": "reboot"})
    case = sandbox / "case.json"
    case.write_text('{"case_id": "C-1", "input": {"alert_id": "ALR-0137"}}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["app", "run", "--case", str(case), "--out", str(sandbox / "out.json")])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    shown = capsys.readouterr().err
    assert stopped.value.code == 1 and "decision" in shown and "Traceback" not in shown

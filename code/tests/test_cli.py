import json
import os
import sys
from pathlib import Path

import pytest

import app.__main__ as cli
from app import runner

REAL_PACK = Path(__file__).resolve().parents[2]
RESULT = {
    "case_id": "C-1", "decision": "rollback", "reason_code": "DEPLOY_REGRESSION", "amount": None,
    "citations": ["ALR-1", "DEP-1", "runbooks/shop", "IP5"], "needs_human": True, "trace_id": "t-1",
    "root_cause_service": "shop", "root_cause_ref": "DEP-1", "fix_target": "DEP-1", "timeline": [], "summary": "",
}
EXPECTED = {"case_id": "C-1", "decision": "rollback", "reason_code": ["DEPLOY_REGRESSION", "CONFIG_CHANGE"],
            "amount": None, "must_cite": ["ALR-1", "DEP-1"], "needs_human": True}


class FakeLLM:
    def __call__(self, role, system, payload):
        return {}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Real pack as input, fake model, and every output folder inside tmp_path."""
    monkeypatch.setenv("DATA_DIR", str(REAL_PACK))
    monkeypatch.setattr(runner, "make_llm", lambda: FakeLLM())
    monkeypatch.setattr(runner, "MOCK_DIR", tmp_path / "mock_system")
    monkeypatch.setattr(runner, "TRACE_DIR", tmp_path / "traces")
    monkeypatch.setattr(runner, "OUT_DIR", tmp_path / "eval_out")     # never overwrite real results in code/out
    monkeypatch.setattr(runner, "LOG_FILE", tmp_path / "logs" / "app.log")
    return tmp_path


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def command(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["app", *argv])
    cli.main()


def test_a_perfect_answer_scores_one():
    assert runner.score_case(RESULT, EXPECTED) == 1.0


def test_each_wrong_field_costs_a_fifth():
    assert runner.score_case({**RESULT, "decision": "restart"}, EXPECTED) == pytest.approx(0.8)
    assert runner.score_case({**RESULT, "needs_human": False}, EXPECTED) == pytest.approx(0.8)
    assert runner.score_case({**RESULT, "citations": ["ALR-1"]}, EXPECTED) == pytest.approx(0.8)
    assert runner.score_case({**RESULT, "reason_code": "MEMORY_LEAK"}, EXPECTED) == pytest.approx(0.8)
    assert runner.score_case({**RESULT, "amount": 5.0}, EXPECTED) == pytest.approx(0.8)


def test_key_numbers_must_appear_in_the_result_when_expected():
    expected = {**EXPECTED, "key_numbers": [42]}
    assert runner.score_case({**RESULT, "timeline": [{"minutes": 42}]}, expected) == 1.0
    assert runner.score_case(RESULT, expected) == pytest.approx(5 / 6)


def test_mock_records_are_written_and_replaced_not_duplicated(tmp_path):
    alert = {"alert_id": "ALR-1", "service": "shop", "severity": "P1"}
    for _ in range(2):
        runner.write_mock(tmp_path, RESULT, alert)
    tickets, actions = records(tmp_path / "itsm_incidents.jsonl"), records(tmp_path / "ops_actions.jsonl")
    assert len(tickets) == len(actions) == 1
    assert tickets[0]["case_id"] == "C-1" and tickets[0]["alert_id"] == "ALR-1" and tickets[0]["priority"] == "P1"
    assert actions[0]["action"] == "rollback" and actions[0]["target"] == "DEP-1"
    assert actions[0]["status"] == "pending_approval"


def test_escalations_open_a_ticket_and_record_the_escalation(tmp_path):
    alert = {"alert_id": "ALR-1", "service": "shop", "severity": "P2"}
    result = {**RESULT, "decision": "escalate", "needs_human": False, "fix_target": None, "root_cause_service": None}
    runner.write_mock(tmp_path, result, alert)
    assert records(tmp_path / "ops_actions.jsonl")[0]["status"] == "recorded"
    assert records(tmp_path / "ops_actions.jsonl")[0]["service"] == "shop"


def test_run_writes_the_result_the_ticket_the_action_and_a_trace(sandbox, monkeypatch):
    out = sandbox / "out" / "result.json"
    command(monkeypatch, "run", "--case", str(REAL_PACK / "samples" / "UC3-S01.json"), "--out", str(out))
    result = json.loads(out.read_text(encoding="utf-8"))
    assert (result["decision"], result["root_cause_ref"]) == ("rollback", "DEP-3037")
    assert records(sandbox / "mock_system" / "itsm_incidents.jsonl")[0]["case_id"] == "UC3-S01"
    assert records(sandbox / "mock_system" / "ops_actions.jsonl")[0]["target"] == "DEP-3037"
    trace = json.loads((sandbox / "traces" / f"{result['trace_id']}.json").read_text(encoding="utf-8"))
    assert trace["route"] == ["change"] and trace["findings"]


def test_run_case_is_an_alias_for_run(sandbox, monkeypatch):
    out = sandbox / "alias.json"
    command(monkeypatch, "run-case", str(REAL_PACK / "samples" / "UC3-S03.json"), "--out", str(out))
    assert json.loads(out.read_text(encoding="utf-8"))["decision"] == "scale_up"


def test_eval_cases_scores_a_folder_and_names_each_case(sandbox, monkeypatch, capsys):
    cases = sandbox / "cases"
    cases.mkdir()
    (sandbox / "expected").mkdir()
    for name in ("UC3-S01", "UC3-S05"):
        (cases / f"{name}.json").write_text((REAL_PACK / "samples" / f"{name}.json").read_text(encoding="utf-8"), encoding="utf-8")
        (sandbox / "expected" / f"{name}.json").write_text(
            (REAL_PACK / "samples" / "expected" / f"{name}.json").read_text(encoding="utf-8"), encoding="utf-8")
    command(monkeypatch, "eval-cases", str(cases))
    shown = capsys.readouterr().out
    assert (sandbox / "eval_out" / "UC3-S01.json").is_file()
    assert "UC3-S01  1.00" in shown and "UC3-S05  1.00" in shown and "Score: 100.0% over 2 cases" in shown


def test_an_unknown_alert_ends_with_a_one_line_error_not_a_traceback(sandbox, monkeypatch, capsys):
    case = sandbox / "bad.json"
    case.write_text(json.dumps({"case_id": "X", "input": {"alert_id": "ALR-404"}}), encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        command(monkeypatch, "run", "--case", str(case), "--out", str(sandbox / "x.json"))
    assert stopped.value.code == 1
    assert "ALR-404" in capsys.readouterr().err
    assert not (sandbox / "x.json").exists()


def test_a_case_without_an_alert_id_ends_with_a_one_line_error(sandbox, monkeypatch, capsys):
    case = sandbox / "empty.json"
    case.write_text(json.dumps({"case_id": "X", "input": {}}), encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        command(monkeypatch, "run", "--case", str(case), "--out", str(sandbox / "x.json"))
    assert stopped.value.code == 1
    assert "alert_id" in capsys.readouterr().err


def test_quotes_around_values_in_the_env_file_are_not_part_of_the_value(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('QUOTE_TEST_A="abc"\nQUOTE_TEST_B=\'def\'\nQUOTE_TEST_C=ghi\n', encoding="utf-8")
    for name in ("QUOTE_TEST_A", "QUOTE_TEST_B", "QUOTE_TEST_C"):
        monkeypatch.delenv(name, raising=False)
    try:
        cli.load_env_file(env_file)
        assert [os.environ[n] for n in ("QUOTE_TEST_A", "QUOTE_TEST_B", "QUOTE_TEST_C")] == ["abc", "def", "ghi"]
    finally:
        for name in ("QUOTE_TEST_A", "QUOTE_TEST_B", "QUOTE_TEST_C"):
            os.environ.pop(name, None)


def test_a_missing_key_is_reported_before_any_work(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(runner.SetupError, match="GROQ_API_KEY"):
        runner.make_llm()

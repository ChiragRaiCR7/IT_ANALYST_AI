"""Entry point for your system. Run these from the code/ folder:

    python -m app run --case ../samples/UC3-S01.json --out out/UC3-S01.json
    python -m app run --case <case.json> --out <result.json> --auto-approve
    python -m app approve <run_id> --action approve|reject|change
    python -m app eval --cases tests/cases
    python -m app serve                       the live dashboard, at http://127.0.0.1:8000

Aliases for the same two commands:

    python -m app run-case <case.json> --out <result.json>
    python -m app eval-cases <folder>

eval writes tests/score.json when it runs tests/cases, in this format:
    {"cases": 20, "score": 85.0, "per_case": [{"case_id": "...", "score": 1.0}]}
score is 0 to 100; each per_case score is 0 to 1.
"""
import argparse
import json
import logging
import os
import sys
import traceback
from pathlib import Path

import groq

from app import runner
from app.runner import run_case, score_case
from app.tools import ToolError

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent

# Mistakes in the setup, not in one case: stop instead of scoring every case 0.
SETUP_ERRORS = (runner.SetupError, groq.AuthenticationError, groq.PermissionDeniedError, groq.NotFoundError,
                groq.BadRequestError, groq.UnprocessableEntityError)


def load_env_file(path: Path) -> None:
    """Load KEY=value lines from code/.env. Variables already set take priority."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":   # KEY="value" is common
                value = value[1:-1]
            os.environ.setdefault(key.strip(), value)


load_env_file(CODE_DIR / ".env")


def approve(run_id: str, action: str) -> None:
    raise runner.SetupError("approve is for Parts B and C. Part A has no approval step: it records the decision as final.")


def cmd_run(args) -> None:
    case = json.loads(Path(args.case).read_text(encoding="utf-8"))
    run_case(case, args.auto_approve, out=Path(args.out))


def cmd_eval(args) -> None:
    cases_dir = Path(args.cases).resolve()
    expected_dir = cases_dir / "expected"
    if not expected_dir.is_dir():
        expected_dir = cases_dir.parent / "expected"
    per_case = []
    for case_file in sorted(cases_dir.glob("*.json")):
        case = json.loads(case_file.read_text(encoding="utf-8"))
        expected = json.loads((expected_dir / case_file.name).read_text(encoding="utf-8"))
        try:
            result = run_case(case, auto_approve=True, out=runner.OUT_DIR / case_file.name)
            score = score_case(result, expected)
        except SETUP_ERRORS:
            raise
        except Exception as e:
            print(f"{case['case_id']}: {type(e).__name__}: {e}", file=sys.stderr)
            traceback.print_exc()   # a code bug must not look like a wrong answer

            score = 0.0
        per_case.append({"case_id": case["case_id"], "score": score})
        print(f"{case['case_id']}  {score:.2f}")
    total = round(100 * sum(c["score"] for c in per_case) / len(per_case), 1) if per_case else 0.0
    print(f"Score: {total}% over {len(per_case)} cases")
    if cases_dir.is_relative_to(CODE_DIR / "tests"):
        report = {"cases": len(per_case), "score": total, "per_case": per_case}
        (CODE_DIR / "tests" / "score.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def cmd_approve(args) -> None:
    approve(args.run_id, args.action)


def cmd_serve(args) -> None:
    from app import server      # only this command needs it
    server.serve(args.port)


def start_logging() -> None:
    """Every task event, model call and HTTP request to Groq goes to logs/app.log. No keys or document text."""
    runner.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=runner.LOG_FILE, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s pid=%(process)d %(name)s: %(message)s")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):   # model text has characters the Windows console cannot print
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="python -m app", description="UC3: IT incident root-cause desk")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="run one case end to end and write the result")
    p.add_argument("--case", required=True, help="case JSON file")
    p.add_argument("--out", required=True, help="where to write the result JSON")
    p.add_argument("--auto-approve", action="store_true", help="approve at the approval step without waiting")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("run-case", help="same as run, with the case file as an argument")
    p.add_argument("case", help="case JSON file")
    p.add_argument("--out", required=True, help="where to write the result JSON")
    p.add_argument("--auto-approve", action="store_true", help="approve at the approval step without waiting")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("eval", help="run every case in a folder and print the score")
    p.add_argument("--cases", required=True, help="folder of case JSON files")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("eval-cases", help="same as eval, with the folder as an argument")
    p.add_argument("cases", help="folder of case JSON files")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("approve", help="resume a paused run")
    p.add_argument("run_id")
    p.add_argument("--action", required=True, choices=["approve", "reject", "change"])
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("serve", help="open the live dashboard on this computer")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=cmd_serve)

    args = parser.parse_args()
    try:
        start_logging()
        args.func(args)
    except (ToolError, runner.ResultError, OSError, json.JSONDecodeError, *SETUP_ERRORS) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

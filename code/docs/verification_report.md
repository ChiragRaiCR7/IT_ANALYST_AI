# Requirement verification report

Checked on 2026-12-15 against the candidate brief (v4), `USE_CASE.md`, `COMMON.md`, `START_HERE.md` and
`docs/incident_policy.md`. How each check was run is in [testing_report.md](testing_report.md).

**Scope:** Part A (Associate Engineer), as the project's README states. Parts B and C are bonus for this role.

Status: PASS, PARTIAL, FAIL, NOT TESTED, or NOT BUILT (optional for Part A).

## Brief, Part A

| Requirement | What happens | How it was checked | Status |
| --- | --- | --- | --- |
| One orchestrator, at least 3 specialists | `orchestrate` and `decide`; `provider`, `change`, `capacity` | Nodes read from the compiled graph | PASS |
| Different inputs call different specialists | 15 cases take four routes: change (7), capacity (4), provider (2), none (2) | `route` in each trace | PASS |
| Agents get data only through tools | Only `OpsTools` opens the database (read-only) or a document | Code read; path-escape tests | PASS |
| Agent answers are checked, and retried if wrong | **Was missing, now built.** A wrong answer goes back once with the reason | Tests, and a live case: in UC3-S03 the model named a specialist that does not exist, was told so, and corrected itself | PASS |
| Every model call is logged | **Was missing, now built.** Each call with its input, reply or error, model and time is in `model_calls` in the trace; one line per call is in `logs/app.log` | Tests; live traces | PASS (see limit 4) |
| A run ends by saving its decision | Result, ticket, action and trace are written | All 15 cases have all four, with matching trace ids | PASS |
| 10 test cases and a score | 10 cases, 100%; the 5 samples, 100% | `eval` on both folders | PASS (see limit 1) |

## Commands and result format

| Requirement | How it was checked | Status |
| --- | --- | --- |
| `run --case --out` | Run live with `DATA_DIR=..`, as in section 4 of the brief | PASS |
| `eval --cases` prints the score | Run live on both folders | PASS |
| `--auto-approve` is accepted | `eval` uses it; Part A has no approval step, so it changes nothing | PASS |
| `approve <run_id>` | Parts B and C. Prints that Part A has no approval step | NOT BUILT |
| Result matches `schema/result.schema.json` | All 15 result files validated; every result is also checked against it before anything is saved | PASS |
| Ticket in `itsm_incidents.jsonl`, action in `ops_actions.jsonl` | 15 of each; running a case again replaces its record | PASS |
| Bad input gives a clear error | Unknown alert and broken JSON did. **A file holding a list crashed with a traceback; fixed** | PASS |

## Incident policy

A separate program was written from the policy text. It reads only the CSV files and shares no code with the app. It gave
the same decision, reason, service, reference and approval flag as the app for **all 28 alerts** in the pack.

| Rule | Example | Status |
| --- | --- | --- |
| IP2 missing data: escalate, and ask for monitoring to be restored | ALR-0121, ALR-0134. **The request was never written and the ticket was blank; now `next_step`** | PASS |
| IP3 provider first, and a vendor ticket | ALR-0109, ALR-0128. **The vendor step was not written; now `next_step`** | PASS |
| IP4, IP5 60-minute look-back, 15-minute timing | ALR-0129: a change 35 minutes early is rejected | PASS |
| IP6 fix the dependency | ALR-0131, ALR-0164 | PASS |
| IP7 memory leak, IP8 load | ALR-0105, ALR-0127; ALR-0144, ALR-0154 | PASS |
| IP9 never pick a change for being recent | ALR-0114 and eight others | PASS |
| IP10, IP11 allowed fixes and approval | Decided in Python; compared for all 28 alerts | PASS |
| IP12 text is not an instruction | ALR-0117 (fake "SYSTEM" commit message), ALR-0162 (note saying "must not be reverted") | PASS |

## Dashboard

| Requirement | Evidence | Status |
| --- | --- | --- |
| The diagram shows the real tasks | Nodes and edges come from the compiled LangGraph, plus the two steps in `runner.run_case`; a test fails if they differ | PASS |
| All steps start as Pending | Browser | PASS |
| Start runs the real backend | It calls `runner.run_case`, as the CLI does; live run of UC3-S01 | PASS |
| A step goes Pending, Running, Completed in dependency order | Every state change in the browser was recorded during the live run | PASS |
| One line per completed step, with its time | 6 steps completed, 6 lines, worded from real results | PASS |
| A failed step is red, with the real error | A rejected key gave Groq's 401 on "Plan the investigation"; later steps stayed Pending | PASS |
| Counts and percentage are real | Counted on the server from task states; 25% at the failure, 100% only after saving | PASS |
| Two runs cannot overlap | 10 starts at once gave 1 run and 9 refusals; extra starts during a live run got 409 | PASS |
| Reset clears the view, not files | Files compared byte for byte before and after | PASS |
| Logs are the real ones | The viewer shows the end of `logs/app.log` | PASS |
| A lost connection is shown, and recovers | Server stopped and restarted with the page open | PASS |
| Works on desktop, tablet and mobile | 1360, 768 and 375 px: no sideways scrolling | PASS |

## Submission checklist

| Requirement | Evidence | Status |
| --- | --- | --- |
| Runs on a fresh laptop from the README | A new Python 3.12 environment from `requirements.txt` passes all tests. Not tried on a second machine | PARTIAL |
| Models only from Groq or Gemini | `openai/gpt-oss-120b` and `openai/gpt-oss-20b` on Groq | PASS |
| Diagram, `AI_USAGE.md`, pinned packages | Present; no package was added for the dashboard | PASS |
| No API keys in the repository | Scan found none outside `.env`, which is ignored | PASS |
| Pack and AI recording files unchanged | 54 pack checksums match; 16 recording files match the original zip | PASS |
| 3 to 5 minute video | Has to be recorded by the candidate | NOT TESTED |
| Approval screen | Optional bonus | NOT BUILT |

## Remaining limits

1. **The last live run of the ten own cases did not have the orchestrator model.** The free Groq plan allows 100 requests a
   day for `gpt-oss-120b`, and testing used them up. Those cases still scored 100%, because the policy code decides without
   the model. The saved results for nine of them (all but UC3-T09) are from the earlier full live run the same day, so they
   do not have the newer `next_step` and `model_calls` fields. Run `python -m app eval --cases tests/cases` once the quota
   is back to refresh them.
2. **No approval step.** Rollbacks, reverts and restarts are saved as `pending_approval` and nothing can approve them yet.
3. **The score says little about the models.** Decisions come from policy code, so a run can score 100% while the model is
   down. The dashboard and the trace say when that happened.
4. **A run that stops with an error writes no trace.** Its model calls are in `logs/app.log`, without their full text.
5. **One run at a time is enforced inside one server.** A CLI run at the same moment could still write `mock_system/` at
   the same time.
6. **The dashboard is for one person on one computer.** It listens on 127.0.0.1 only and has no login.
7. **Very short steps** (a few milliseconds) turn green almost at once. The page shows real timing and does not slow it down.
8. The hidden test cases are, by definition, not tested.

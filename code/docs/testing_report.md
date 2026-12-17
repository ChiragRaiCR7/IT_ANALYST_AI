# Testing report

Run on 2026-12-15 on Windows 10 with Python 3.12.13; tests and live runs repeated on 2026-12-17 with the final code. What each result means for the brief is in
[verification_report.md](verification_report.md).

## Results

| Check | Result |
| --- | --- |
| Unit, integration and server tests (`python -m pytest`) | 144 passed |
| Same tests in a new environment made from `requirements.txt` | 136 passed on 2026-12-15; not repeated since, and the packages have not changed |
| Installed packages against the pinned versions | All match |
| Python compile check, JavaScript syntax check | Clean |
| Static analysis | Pyflakes and Bandit: no findings (Ruff could not be installed here) |
| Independent policy program against the app, all 28 alerts | 28 agree |
| Live: the five samples, both models | 100% (2026-12-17) |
| Live: the ten own cases, both models | 100% (2026-12-17) |
| Traces of those 15 runs | 39 model calls, all logged, none failed or rejected; each ticket and action names its own trace |
| Result files against the JSON Schema | 15 valid |
| Pack checksums; AI recording files against the original zip | 54 match; 16 match |
| Scan for API keys and the Groq account id | None outside `.env` |

| Test file | Tests | Covers |
| --- | --- | --- |
| `test_data_tools.py` | 27 | Tools, metric rules, path safety |
| `test_graph.py` | 22 | Routing, the samples, model failures |
| `test_specialists.py` | 13 | Timing rules at their edges, tie-break |
| `test_llm.py` | 11 | The Groq wrapper's errors |
| `test_cli.py` | 12 | Commands, scoring, saved files |
| `test_result_check.py` | 8 | The schema check before anything is saved |
| `test_model_checks.py` | 23 | New: checked answers, the retry, the call log, next steps |
| `test_server.py` | 28 | New: task events, parallel specialists, the API, failures, overlapping starts, reset |

The automated tests use a stand-in model, so they cost nothing and need no key. The live rows used Groq.

## Dashboard, in a real browser

| Scenario | What was seen |
| --- | --- |
| First load | 8 steps, all Pending, 0%, no console errors |
| UC3-S01, live models | Check, triage, plan, change, decide, save, each Running and then Completed; provider and capacity Skipped; 0, 12, 25, 50, 67, 83 and 100%, changing only when a step completed |
| UC3-S05, no monitoring data | All three specialists Skipped; the line around them lights up; no model call |
| Rejected API key | "Plan the investigation" red with Groq's 401; five steps stay Pending; 25% |
| Daily model limit reached | Run completes, with a warning that the policy decided without the model |
| Three more starts during a run | All refused (409) |
| Reset | All Pending, activity empty, files unchanged |
| Server stopped, then restarted | "Not connected", Start disabled; recovers without a reload |
| 375, 768 and 1360 px wide | No sideways scrolling; every button at least 44 px high |

## Problems found and fixed

| Problem | Fix |
| --- | --- |
| A wrong model answer was never retried (Part A) | `ask()` checks each answer and sends a wrong one back once with the reason |
| Model calls were not logged (Part A) | `CallLog` records every call |
| A rejected answer's text could still reach the ticket, arguing for a different fix | A rejected answer is dropped whole |
| Tickets for missing data were blank; the steps IP2 and IP3 ask for were not written | `next_step`, worded by the policy code |
| A case file holding a list crashed with a traceback | One-line error |
| A test overwrote real files in `out/` | The test writes to a temporary folder |
| A request too large for Groq, or Groq over capacity, crashed the run | Treated like a rate limit: the policy still answers |
| The routing prompt did not name the specialists, so 8 of 15 cases needed a second call | The prompt names them; none did in the next run |
| Groq's error text put the account id into traces | Hidden before anything is saved or shown |
| New server: a refused request could look like a dropped connection on Windows | The request is read before it is refused |
| New page: the header was too wide on a phone; a reconnect could change the selected case | Fixed and checked again |

## Not tested

- A second computer, macOS, Linux, Firefox or Safari.
- A screen reader. Labels, focus outlines and live regions are in place, but nobody has listened to them.

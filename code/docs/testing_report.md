# Testing report

Run on 2026-12-15 on Windows 10 with Python 3.12.13; tests and live runs repeated on 2026-12-17. The Streamlit screen was added and tested on 2026-12-18. What each result means for the brief is in
[verification_report.md](verification_report.md).

## Results

| Check | Result |
| --- | --- |
| Unit, integration and screen tests (`python -m pytest`) | 152 passed (2026-12-18) |
| Same tests in a new environment made from `requirements.txt` | 152 passed (2026-12-18, with Streamlit added) |
| Installed packages against the pinned versions | All match |
| Python compile check, JavaScript syntax check | Clean |
| Static analysis | Pyflakes: no findings (2026-12-18). Bandit: none on 2026-12-15; not repeated for the Streamlit screen, as it could not be installed |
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
| `test_runs.py` | 16 | Task events, parallel specialists, background runs, failures, overlapping starts |
| `test_screen.py` | 20 | New: run ID and log capture, graph states, the Streamlit screen with the real pipeline |

The automated tests use a stand-in model, so they cost nothing and need no key. The live rows used Groq.

## Streamlit screen, in a real browser (2026-12-18)

| Scenario | What was seen |
| --- | --- |
| UC3-S01, live models | 23 log lines with three requests to Groq; provider and capacity skipped; rollback DEP-3037 in 3.9 s |
| Two specialists at once (slow stand-in model) | Both Running together, the other routes grey, log lines arriving during the run |
| Both specialists fail (stand-in) | Both nodes red, later nodes unchanged, errors red in the log, status Failed |
| A model answer that cannot be used (stand-in) | Run completes, with a warning that the policy decided without the model |
| Open a case, then Back | Returns to the list of 15 cases |
| 375, 820 and 1280 px wide | Layout adapts, specialists stacked on a phone. Sideways scrolling measured at 375 px: none |
| Requests made by the page | Only to 127.0.0.1; no console errors |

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

## Not tested

- A second computer, macOS, Linux, Firefox or Safari.
- A screen reader. Labels, focus outlines and live regions are in place, but nobody has listened to them.

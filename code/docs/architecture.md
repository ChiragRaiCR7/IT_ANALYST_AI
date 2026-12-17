# Architecture: agents, tools and data

```mermaid
flowchart TD
    CLI["python -m app run | run-case | eval | eval-cases"] --> RUN["runner.run_case"]
    ST["Streamlit screen<br/>streamlit_app.py, app/screen"] <-->|"start, live state, run log"| RS["runs.py<br/>starts runs, keeps their state"]
    RS --> RUN
    RUN -.->|"task events (events.py)"| RS
    RUN --> G

    subgraph G["LangGraph StateGraph: state is a TypedDict held in RAM"]
        T["triage<br/>(Python, no model)"] --> O["orchestrate<br/>gpt-oss-120b proposes specialists"]
        O -->|"route_specialists (routing.py)"| P["provider specialist<br/>gpt-oss-20b"]
        O -->|"route_specialists"| C["change specialist<br/>gpt-oss-20b"]
        O -->|"route_specialists"| K["capacity specialist<br/>gpt-oss-20b"]
        O -->|"no data, or nothing to check"| D
        P --> D["decide<br/>gpt-oss-120b picks among causes the policy allows"]
        C --> D
        K --> D
    end

    D --> POL["policy.py: IP2-IP11 as code<br/>decision, reason code, approval, citations"]
    POL --> OUT["result.json<br/>checked against schema/result.schema.json<br/>before anything is saved"]
    RUN --> MOCK["mock_system/<br/>itsm_incidents.jsonl, ops_actions.jsonl"]
    RUN --> TR["traces/&lt;trace_id&gt;.json<br/>includes every model call"]
    RUN --> LOG["logs/app.log"]

    subgraph TOOLS["OpsTools: the only way to reach DATA_DIR (read-only)"]
        direction LR
        F1["get_alert, get_dependencies, get_changes,<br/>get_provider_incidents, get_allowed_fixes"]
        F2["analyze_metrics<br/>(signals.py: onset, leak, load, coverage)"]
        F3["read_policy, read_runbook,<br/>read_change_note, read_postmortems"]
    end

    T --> TOOLS
    P --> TOOLS
    C --> TOOLS
    K --> TOOLS
    D --> TOOLS

    TOOLS --> DB[("data/ops.sqlite<br/>8 tables")]
    TOOLS --> DOCS[("docs/*.md<br/>policy, runbooks, postmortems, change notes")]
```

## Which specialists run

| Situation (from `triage`) | Specialists that run |
| --- | --- |
| Under 30 minutes of metrics in the hour before the alert (IP2) | none; escalate `INSUFFICIENT_EVIDENCE` |
| An outside provider incident overlaps the hour (IP3) | `provider` only |
| Deployments or config changes in the 60-minute window (IP4) | `change`, plus whatever the orchestrator asked for |
| Steady memory climb above 90%, or CPU above 90% with high traffic (IP7, IP8) | `capacity`, plus whatever the orchestrator asked for |
| None of the above | none; escalate `INSUFFICIENT_EVIDENCE` (IP9) |

## What is in the graph state

`case_id`, `run_id`, `alert`, `triage`, `requested` (the orchestrator's proposal), `findings` (one entry per specialist, merged
by concatenation), `errors` (model failures), `route` and `result`. `model_calls` is added when the run ends. The state is the only memory; nothing is stored between runs.

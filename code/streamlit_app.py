"""The Streamlit screen. Start it from the code/ folder:

    python -m streamlit run streamlit_app.py

It starts the same runs as `python -m app run` and shows each one while it happens: app/runs.py runs the case in a
thread and keeps its state, and this page reads that state every half second until the run ends.
"""
import json
import os
from html import escape
from pathlib import Path

import streamlit as st

from app import runner, runs
from app.__main__ import start_logging      # importing it also loads code/.env
from app.llm import model_for
from app.screen import view

ASSETS = Path(view.__file__).parent
POLL_SECONDS = 0.5


def component(name: str):
    html, css, js = ((ASSETS / f"{name}.{kind}").read_text(encoding="utf-8") for kind in ("html", "css", "js"))
    return st.components.v2.component(f"incident_{name}", html=html, css=css, js=js)


@st.cache_resource
def backend() -> runs.RunState:
    """One state for the whole process, so a reload or a second tab shows the same run and two runs never overlap."""
    start_logging()
    return runs.RunState()


@st.cache_data
def cases() -> dict[str, dict]:
    return {case["id"]: case for case in runs.describe_cases()}


def open_case(case_id: str) -> None:
    st.query_params["case"] = case_id


def start_run(case_id: str) -> None:
    try:
        runs.start(backend(), case_id, runs.case_files()[case_id])
    except runs.Busy as error:
        st.session_state.refused = f"{error}. Wait for it to finish, then select Run again."


def state_for(case_id: str) -> dict:
    """The run to show on this case's page: its own, or an empty one if the last run was for another case."""
    snapshot = backend().snapshot()
    return snapshot if snapshot["case_id"] == case_id else runs.RunState().snapshot()


def configuration(case_id: str) -> str:
    rows = {
        "Case file": runs.case_files()[case_id],
        "Data pack (DATA_DIR)": runner.data_dir(),
        "Orchestrator model": model_for("orchestrator"),
        "Specialist model": model_for("specialist"),
        "Groq address": os.environ.get("GROQ_BASE_URL") or "Groq's default",
        "Groq key": "Set" if os.environ.get("GROQ_API_KEY") else "Missing. Add GROQ_API_KEY to code/.env",
        "Result file": runner.OUT_DIR / f"{case_id}.json",
    }
    return '<div class="config"><dl>' + "".join(
        f"<dt>{escape(name)}</dt><dd>{escape(str(value))}</dd>" for name, value in rows.items()) + "</dl></div>"


def list_page() -> None:
    st.title("Incident root-cause desk", anchor=False)
    st.write("Open an alert case to run the agents on it.")
    running = backend().snapshot()
    for case in cases().values():
        with st.container(key=f"case-{case['id']}", horizontal=True, vertical_alignment="center"):
            st.html(view.case_html(case))
            busy = running["status"] == "running" and running["case_id"] == case["id"]
            st.button("Running" if busy else "Open", key=f"open-{case['id']}", on_click=open_case, args=(case["id"],))


def toolbar(case_id: str, snapshot: dict) -> None:
    running = backend().snapshot()["status"] == "running"
    result = snapshot["result"]
    with st.container(key="actions", horizontal=True, horizontal_alignment="right"):
        st.button("Back", key="back", icon=":material/arrow_back:", on_click=st.query_params.clear)
        if st.button("Refresh", key="refresh", icon=":material/refresh:", help="Read the cases and the run again"):
            cases.clear()
            st.rerun()
        with st.popover("Configuration", key="configuration", icon=":material/tune:"):
            st.html(configuration(case_id))
            st.caption("To change these, edit code/.env and start the screen again.")
        st.button("Run", key="run", icon=":material/play_arrow:", disabled=running, on_click=start_run, args=(case_id,))
        st.download_button("Export JSON", json.dumps(result, indent=2, ensure_ascii=False) if result else "",
                           key="export", file_name=f"{case_id}.json", mime="application/json", on_click="ignore",
                           icon=":material/download:", disabled=not result,
                           help=None if result else "Available when a run has finished")


def live(case_id: str, draw_graph, draw_logs) -> None:
    """The graph and the log. While a run is going, only this part of the page is drawn again."""
    snapshot = state_for(case_id)
    draw_graph(key="graph", data=view.diagram(snapshot))
    draw_logs(key="logs", data={k: snapshot[k] for k in ("run_id", "status", "started_at", "finished_at", "logs")})
    if st.session_state.polling and backend().snapshot()["status"] != "running":
        st.rerun()      # the run has ended: draw the whole page once more and stop polling


def case_page(case_id: str) -> None:
    draw_graph, draw_logs = component("graph"), component("logs")
    alert = cases()[case_id]["alert"]
    snapshot = state_for(case_id)
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container(key="heading", width="stretch"):
            st.title(f"Root cause of {alert['alert_id']}" if alert else case_id, anchor=False)
            st.write(f"Case {case_id}" + (f": {alert['metric']} on {alert['service']}" if alert else ""))
        with st.container(key="toolbar", width="content"):
            toolbar(case_id, snapshot)
    if refused := st.session_state.pop("refused", None):
        st.warning(refused)
    if problem := view.problem_html(snapshot):
        st.html(problem)
    st.html(view.counts_html())
    st.session_state.polling = backend().snapshot()["status"] == "running"
    st.fragment(live, run_every=POLL_SECONDS if st.session_state.polling else None)(case_id, draw_graph, draw_logs)
    if snapshot["result"]:
        st.html(view.decision_html(snapshot["result"]))


st.set_page_config(page_title="Incident root-cause desk", page_icon=":material/account_tree:", layout="wide")
st.html(ASSETS / "page.css")
selected = st.query_params.get("case")
if selected in cases():
    case_page(selected)
else:
    list_page()

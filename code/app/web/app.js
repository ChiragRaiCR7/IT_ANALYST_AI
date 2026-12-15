// Draws what the backend reports. Nothing here decides a step's state: every state comes from /api/events.
"use strict";

const $ = (id) => document.getElementById(id);
const WORDS = { pending: "Pending", running: "Running", completed: "Completed", failed: "Failed", skipped: "Skipped" };
const OVERALL = { idle: ["Not started", "pending"], running: ["Running", "running"], completed: ["Completed", "completed"], failed: ["Failed", "failed"] };

let workflow = null;      // tasks, edges and cases from /api/workflow
let state = null;         // the latest snapshot from the backend
let connected = false;
let requestError = "";    // why the last button press was refused
let drawn = false;        // whether a snapshot has been shown since the page loaded
const nodes = {};

function element(tag, text, className) {
  const made = document.createElement(tag);
  if (text !== undefined) made.textContent = text;    // textContent only: model text is never treated as HTML
  if (className) made.className = className;
  return made;
}

// --- talking to the backend ---

async function post(path, body) {
  requestError = "";
  try {
    const reply = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!reply.ok) requestError = (await reply.json()).error;
  } catch {
    requestError = "The backend did not answer. Check that \"python -m app serve\" is still running.";
  }
  render();
}

async function load() {
  try {
    const reply = await fetch("/api/workflow");
    if (!reply.ok) throw new Error(reply.status);
    workflow = await reply.json();
  } catch {
    setTimeout(load, 2000);
    return;
  }
  build();
  const events = new EventSource("/api/events");      // reconnects by itself, and then receives the whole state again
  events.onopen = () => { connected = true; render(); };
  events.onerror = () => { connected = false; render(); };
  events.onmessage = (message) => { connected = true; state = JSON.parse(message.data); render(); };
}

// --- one-time setup ---

function build() {
  for (const task of workflow.tasks) {
    const node = element("button", undefined, "node");
    node.type = "button";
    node.style.gridArea = task.id;
    node.setAttribute("aria-pressed", "false");
    node.append(element("strong", task.name), element("span", "", "state"), element("span", "", "message"));
    node.addEventListener("click", () => select(task));
    nodes[task.id] = node;
    $("diagram").append(node);
  }
  for (const edge of workflow.edges) {
    edge.path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    $("lines").append(edge.path);
  }
  for (const { id, about } of workflow.cases) {
    const option = element("option", `${id} (${about})`);
    option.value = id;
    $("case").append(option);
  }
  new ResizeObserver(drawLines).observe($("diagram"));
}

function select(task) {
  for (const [id, node] of Object.entries(nodes)) node.setAttribute("aria-pressed", String(id === task.id));
  $("about").textContent = `${task.name}: ${task.about} ${task.model ? `Model: ${task.model}.` : "Plain Python, no model."}`;
}

// --- drawing ---

function drawLines() {
  const frame = $("diagram").getBoundingClientRect();
  const box = (id) => {
    const r = nodes[id].getBoundingClientRect();
    const left = r.left - frame.left, top = r.top - frame.top;
    return { left, top, right: left + r.width, bottom: top + r.height, midX: left + r.width / 2, midY: top + r.height / 2 };
  };
  const across = box("triage").left > box("intake").right;     // side by side on wide screens, stacked on narrow ones
  for (const { from, to, path } of workflow.edges) {
    const a = box(from), b = box(to);
    let line;
    if (from === "orchestrate" && to === "decide") {           // the route that needs no specialist goes around them
      const lane = across ? box("capacity").bottom + 24 : frame.width - 6;
      line = across
        ? `M${a.midX} ${a.bottom} C${a.midX} ${lane} ${a.midX + 20} ${lane} ${a.right + 30} ${lane} H${b.left - 30} C${b.midX - 20} ${lane} ${b.midX} ${lane} ${b.midX} ${b.bottom}`
        : `M${a.right} ${a.midY} H${lane - 10} Q${lane} ${a.midY} ${lane} ${a.midY + 10} V${b.midY - 10} Q${lane} ${b.midY} ${lane - 10} ${b.midY} H${b.right}`;
    } else if (across) {
      const half = (a.right + b.left) / 2;
      line = `M${a.right} ${a.midY} C${half} ${a.midY} ${half} ${b.midY} ${b.left} ${b.midY}`;
    } else {
      const half = (a.bottom + b.top) / 2;
      line = `M${a.midX} ${a.bottom} C${a.midX} ${half} ${b.midX} ${half} ${b.midX} ${b.top}`;
    }
    path.setAttribute("d", line);
  }
}

function edgeState({ from, to }) {
  const status = (id) => state.tasks[id].status;
  if (status(from) === "skipped" || status(to) === "skipped") return "skipped";
  if (from === "orchestrate" && to === "decide") {
    const specialists = workflow.edges.filter((e) => e.from === from && e.to !== to).map((e) => status(e.to));
    if (specialists.some((s) => ["running", "completed", "failed"].includes(s))) return "skipped";
  }
  return status(from) === "completed" ? status(to) : "pending";
}

function seconds(task) {
  const end = task.finished_at ? new Date(task.finished_at) : new Date();
  return Math.max(0, (end - new Date(task.started_at)) / 1000);
}

function stateLine(task) {
  if (task.status === "running") return `Running, ${Math.floor(seconds(task))} s`;
  if (task.started_at && task.finished_at) return `${WORDS[task.status]} in ${seconds(task).toFixed(seconds(task) < 10 ? 2 : 0)} s`;
  return WORDS[task.status];
}

function rows(list, pairs) {
  list.replaceChildren(...pairs.map(([name, value]) => {
    const row = element("div");
    row.append(element("dt", name), element("dd", String(value)));
    return row;
  }));
}

function render() {
  $("backend").textContent = connected ? "Connected" : "Not connected";
  $("backend").dataset.state = connected ? "completed" : "failed";

  const running = state?.status === "running";
  const ready = connected && state && !running;
  $("case").disabled = $("start").disabled = !ready;
  $("reset").disabled = !ready || state.status === "idle";
  $("logs").disabled = !connected;
  renderProblem();
  if (!state) return;

  const [word, look] = OVERALL[state.status];
  $("workflow").textContent = connected ? word : `${word} (last known)`;
  $("workflow").dataset.state = look;
  if (state.case_id && (running || !drawn)) $("case").value = state.case_id;    // otherwise the choice is the user's
  drawn = true;

  for (const [id, task] of Object.entries(state.tasks)) {
    nodes[id].dataset.state = task.status;
    nodes[id].querySelector(".state").textContent = stateLine(task);
    nodes[id].querySelector(".message").textContent = task.message ?? "";
  }
  for (const edge of workflow.edges) edge.path.dataset.state = edgeState(edge);
  drawLines();

  const done = state.events.filter((event) => event.status === "completed");
  if ($("activity").childElementCount > done.length) $("activity").replaceChildren();
  for (const event of done.slice($("activity").childElementCount)) {     // add only new lines, so they are announced once
    const line = element("li"), time = element("time", new Date(event.timestamp).toLocaleTimeString([], { hour12: false }));
    time.dateTime = event.timestamp;
    line.append(time, element("span", event.message));
    $("activity").append(line);
  }
  $("no-activity").hidden = done.length > 0;

  const { percent, total, completed, running: active, failed, pending, skipped } = state.summary;
  $("bar").value = percent;
  $("percent").textContent = `${percent}%`;
  rows($("summary"), [["Total steps", total], ["Completed", completed], ["Running", active], ["Failed", failed], ["Pending", pending], ["Skipped", skipped]]);

  renderDecision(state.result);
}

function renderProblem() {
  const lines = [];
  let kind = "error";
  if (!connected && state) lines.push("Connection to the backend lost. Trying again; the steps below are the last known state.");
  if (requestError) lines.push(requestError);
  if (state?.error) {
    const failed = workflow.tasks.find((task) => state.tasks[task.id].status === "failed");
    lines.push(`${failed ? `"${failed.name}" failed` : "The workflow failed"}: ${state.error}`);
  }
  if (!lines.length && state?.warnings.length) {
    kind = "warning";
    lines.push("The model's answer could not be used for part of this run, so the policy rules decided without it.", ...state.warnings);
  }
  const text = lines.join("\n");
  if ($("problem").dataset.text === text) return;       // do not announce the same problem twice
  $("problem").dataset.text = text;
  $("problem").dataset.kind = kind;
  $("problem").hidden = !lines.length;
  $("problem").replaceChildren(...lines.map((line) => element("p", line)));
}

function renderDecision(result) {
  $("decision").hidden = !result;
  if (!result) return;
  $("next-step").textContent = result.next_step;
  $("why").textContent = result.summary;
  rows($("facts"), [
    ["Decision", `${result.decision} (${result.reason_code})`],
    ["Cause", [result.root_cause_ref, result.root_cause_service].filter(Boolean).join(" on ") || "Not established"],
    ["Based on", result.citations.join(", ")],
    ["Approval", result.needs_human ? "The on-call engineer must approve this action" : "Not needed"],
    ["Model calls", state.model_calls],
    ["Saved to", `mock_system ticket INC-${result.case_id}, code/out/${state.case_id}.json, code/traces/${result.trace_id}.json`],
  ]);
}

// --- controls ---

$("controls").addEventListener("submit", (event) => {
  event.preventDefault();
  $("start").disabled = true;                           // the backend also refuses a second run
  post("/api/start", { case_id: $("case").value });
});
$("reset").addEventListener("click", () => post("/api/reset", {}));
$("logs").addEventListener("click", async () => {
  try {
    const reply = await fetch("/api/logs");
    $("log-text").textContent = (await reply.text()) || "Nothing logged yet. Start a workflow first.";
  } catch {
    $("log-text").textContent = "The backend did not answer, so the logs could not be read.";
  }
  $("log-view").showModal();
  $("log-text").scrollTop = $("log-text").scrollHeight;
});
$("close-logs").addEventListener("click", () => $("log-view").close());
setInterval(() => { if (connected && state?.status === "running") render(); }, 1000);     // keeps "Running, 3 s" counting

load();

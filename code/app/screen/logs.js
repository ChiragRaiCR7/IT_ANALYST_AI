// Shows the run's log lines as the backend writes them.
const WORDS = { idle: "Not started", running: "Running", completed: "Completed", failed: "Failed" };
const shown = new WeakMap();      // which run each log panel is showing

const clock = (time) => new Date(time).toLocaleTimeString("en-US");

function row(line, number) {
  const made = document.createElement("tr");
  made.dataset.level = line.level;
  for (const text of [number, clock(line.time), line.level, line.message]) {
    made.append(Object.assign(document.createElement("td"), { textContent: text }));    // textContent: never HTML
  }
  return made;
}

function closing({ status, started_at, finished_at }) {
  if (status === "running") return `Started ${new Date(started_at).toLocaleString("en-US")}`;
  if (!finished_at) return "Each step, model call and request to Groq adds a line.";
  const seconds = (new Date(finished_at) - new Date(started_at)) / 1000;
  return `Finished ${new Date(finished_at).toLocaleString("en-US")} after ${seconds.toFixed(1)} s`;
}

export default function ({ data, parentElement }) {
  const $ = (name) => parentElement.querySelector(name);
  const body = $("tbody"), scroll = $(".scroll");
  if (shown.get(parentElement) !== data.run_id) {      // another run: start again
    shown.set(parentElement, data.run_id);
    body.replaceChildren();
  }
  const atEnd = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 40;
  const from = body.childElementCount;
  body.append(...data.logs.slice(from).map((line, i) => row(line, from + i + 1)));
  if (atEnd && data.logs.length > from) scroll.scrollTop = scroll.scrollHeight;      // follow, unless the reader scrolled up
  $(".empty").hidden = data.logs.length > 0;
  $(".run").textContent = data.run_id ? `Run ID: ${data.run_id}` : "No run yet";
  $(".pill").dataset.status = data.status;
  if ($(".pill").textContent !== WORDS[data.status]) $(".pill").textContent = WORDS[data.status];
  $("footer").textContent = closing(data);
}

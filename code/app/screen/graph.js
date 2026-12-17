// Draws the workflow. Every state comes from Python (app/screen/view.py); this file only places and updates it.
const SVG = "http://www.w3.org/2000/svg";
const NARROW = 700;                       // below this width the specialists are stacked instead of side by side
const WORDS = { running: "Running", completed: "Done", failed: "Failed", skipped: "Skipped" };
const SPECIALISTS = ["provider", "change", "capacity"];
const views = new WeakMap();

function layout(narrow, width) {
  const box = {}, w = narrow ? Math.min(236, width - 104) : 190, h = 64, small = 40;
  const world = narrow ? width : 900, middle = world / 2;
  let y = 24;
  const place = (id, x, gap, height = h, boxWidth = w) => {
    box[id] = { x: x - boxWidth / 2, y, w: boxWidth, h: height, mid: x, bottom: y + height };
    y += height + gap;
  };
  place("start", middle, 36, small);
  place("intake", middle, 36);
  place("triage", middle, 36);
  place("orchestrate", middle, narrow ? 60 : 86);
  if (narrow) {
    SPECIALISTS.forEach((id) => place(id, middle, 60));
  } else {
    const row = y;
    SPECIALISTS.forEach((id, i) => { y = row; place(id, middle - 330 + i * 220, 62); });
  }
  place("decide", middle, 36);
  place("save", middle, 36);
  place("end", middle, narrow ? 76 : 24, small, 104);      // narrow: room for the zoom buttons
  return { box, width: world, height: y, narrow, lane: middle + 330 };
}

// A line through points with rounded corners.
function rounded(points, r = 8) {
  let d = `M${points[0]}`;
  for (let i = 1; i < points.length - 1; i++) {
    const [a, b, c] = [points[i - 1], points[i], points[i + 1]];
    const step = (p) => {
      const length = Math.hypot(p[0] - b[0], p[1] - b[1]) || 1, t = Math.min(r, length / 2) / length;
      return [b[0] + (p[0] - b[0]) * t, b[1] + (p[1] - b[1]) * t];
    };
    d += `L${step(a)}Q${b} ${step(c)}`;
  }
  return `${d}L${points.at(-1)}`;
}

function route(edge, { box, narrow, lane }) {
  const a = box[edge.from], b = box[edge.to];
  if (!edge.conditional && !SPECIALISTS.includes(edge.from)) return { points: [[a.mid, a.bottom], [b.mid, b.y]] };
  if (narrow) {
    const left = a.x - 22, right = a.x + a.w + 22;
    if (!edge.conditional) {                                        // specialist to decision, down the right side
      return { points: [[a.x + a.w, a.y + a.h / 2], [right, a.y + a.h / 2], [right, b.y + b.h / 2], [b.x + b.w, b.y + b.h / 2]] };
    }
    const turn = b.y - 44, label = [b.mid, b.y - 26];               // down the left side, then in from above
    if (edge.to === SPECIALISTS[0]) return { points: [[a.mid, a.bottom], [b.mid, b.y]], label };
    return { points: [[a.x, a.y + a.h / 2], [left, a.y + a.h / 2], [left, turn], [b.mid, turn], [b.mid, b.y]], label };
  }
  if (edge.conditional) {
    const port = [...SPECIALISTS, "decide"].indexOf(edge.to);
    const from = a.mid - 48 + port * 32, turn = a.bottom + 24;
    if (edge.to === "decide") {                                     // past the specialists, in from the right
      return { points: [[from, a.bottom], [from, turn], [lane, turn], [lane, b.y + b.h / 2], [b.x + b.w, b.y + b.h / 2]], label: [lane, a.bottom + 50] };
    }
    return { points: [[from, a.bottom], [from, turn], [b.mid, turn], [b.mid, b.y]], label: [b.mid, a.bottom + 50] };
  }
  const to = b.mid + (SPECIALISTS.indexOf(edge.from) - 1) * 40, turn = b.y - 30;
  return { points: [[a.mid, a.bottom], [a.mid, turn], [to, turn], [to, b.y]] };
}

function make(tag, className, text) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text) made.textContent = text;
  return made;
}

class Graph {
  constructor(root) {
    this.canvas = root.querySelector(".canvas");
    this.world = root.querySelector(".world");
    this.zoom = 1;
    this.pan = [0, 0];
    this.resize = new ResizeObserver(() => this.draw());
    this.resize.observe(this.canvas);
    for (const button of root.querySelectorAll("[data-zoom]")) button.onclick = () => this.zoomTo(button.dataset.zoom);
    this.canvas.onpointerdown = (e) => this.drag(e);
  }

  // Rebuilds the drawing when its shape changes, and otherwise only updates states, so animations keep running.
  draw() {
    const width = this.canvas.clientWidth;
    if (!this.data || !width) return;
    const narrow = width < NARROW, shape = narrow ? `narrow-${width}` : "wide";
    if (shape !== this.shape) {
      this.shape = shape;
      this.plan = layout(narrow, width);
      this.build();
    }
    this.fit = Math.min(1, width / this.plan.width);
    this.canvas.style.height = `${this.plan.height * this.fit}px`;
    this.move();
    this.update();
  }

  build() {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("width", this.plan.width);
    svg.setAttribute("height", this.plan.height);
    svg.setAttribute("aria-hidden", "true");
    // One arrowhead per state, because a marker cannot take its line's colour in every browser.
    svg.innerHTML = `<defs>${Object.entries({ pending: "#66758c", choice: "#d9530b", running: "#a86a08", completed: "#0d7a5f", failed: "#b92f2b", skipped: "#b9c3d0" })
      .map(([id, colour]) => `<marker id="arrow-${id}" viewBox="0 0 8 8" refX="13" refY="4" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 0L8 4L0 8Z" style="fill:${colour};stroke:none"/></marker>`).join("")}</defs>`;
    this.world.replaceChildren(svg);
    this.world.style.width = `${this.plan.width}px`;
    this.world.style.height = `${this.plan.height}px`;
    const ports = document.createElementNS(SVG, "svg");      // above the nodes, as they sit on their borders
    ports.setAttribute("aria-hidden", "true");
    this.paths = this.data.edges.map((edge) => {
      const { points, label } = route(edge, this.plan), path = document.createElementNS(SVG, "path");
      path.setAttribute("d", rounded(points));
      if (edge.conditional) path.classList.add("conditional");
      svg.append(path);
      for (const [x, y] of [points[0], points.at(-1)]) {
        ports.innerHTML += `<circle class="port" cx="${x}" cy="${y}" r="4"/><circle class="dot" cx="${x}" cy="${y}" r="1.5"/>`;
      }
      let tag = null;
      if (label) {
        tag = make("span", "label", edge.label);
        tag.style.left = `${label[0]}px`;
        tag.style.top = `${label[1]}px`;
        this.world.append(tag);
      }
      return { path, tag };
    });
    this.nodes = {};
    for (const node of this.data.nodes) {
      const at = this.plan.box[node.id], card = make("div", "node"), top = make("div", "top");
      Object.assign(card.style, { left: `${at.x}px`, top: `${at.y}px`, width: `${at.w}px`, height: `${at.h}px` });
      card.dataset.kind = node.kind;
      if (node.about) card.title = node.about;
      const badge = make("span", "badge");
      if (node.code) {
        top.append(make("span", "", node.kind === "conditional" ? "Conditional" : "Node"), badge);
        card.append(top, make("strong", "", node.name), make("code", "", node.code));
      } else {
        card.append(make("strong", "", node.name));
      }
      this.world.append(card);
      this.nodes[node.id] = { card, badge };
    }
    this.world.append(ports);
  }

  update() {
    for (const node of this.data.nodes) {
      const { card, badge } = this.nodes[node.id];
      card.dataset.status = node.status;
      const time = node.seconds === null || node.status === "pending" ? "" : ` ${node.seconds.toFixed(node.status === "running" ? 0 : 1)} s`;
      badge.textContent = (WORDS[node.status] ?? "") + time;
    }
    this.data.edges.forEach((edge, i) => {
      const { path, tag } = this.paths[i];
      path.dataset.status = edge.status;
      if (tag) tag.dataset.status = edge.status;
      path.setAttribute("marker-end", `url(#arrow-${edge.status === "pending" && edge.conditional ? "choice" : edge.status})`);
      if (edge.status === "skipped") path.parentNode.insertBefore(path, path.parentNode.children[1]);   // under the taken route
    });
  }

  move() {
    const scale = this.fit * this.zoom, left = (this.canvas.clientWidth - this.plan.width * scale) / 2;
    this.world.style.transform = `translate(${left + this.pan[0]}px, ${this.pan[1]}px) scale(${scale})`;
  }

  zoomTo(how) {
    if (how === "fit") { this.zoom = 1; this.pan = [0, 0]; }
    else {
      const before = this.zoom, middle = this.canvas.clientHeight / 2;
      this.zoom = Math.min(2.5, Math.max(0.5, before * (how === "in" ? 1.25 : 0.8)));
      const change = this.zoom / before;                 // keep the middle of the view where it is
      this.pan = [this.pan[0] * change, middle - (middle - this.pan[1]) * change];
    }
    this.move();
  }

  drag(event) {
    if (event.target.closest("button") || event.button !== 0) return;
    if (event.pointerType === "touch" && this.zoom <= 1) return;        // let a finger scroll the page
    const from = [event.clientX - this.pan[0], event.clientY - this.pan[1]];
    this.canvas.setPointerCapture(event.pointerId);
    this.canvas.classList.add("dragging");
    this.canvas.onpointermove = (e) => { this.pan = [e.clientX - from[0], e.clientY - from[1]]; this.move(); };
    this.canvas.onpointerup = this.canvas.onpointercancel = () => {
      this.canvas.onpointermove = null;
      this.canvas.classList.remove("dragging");
    };
  }
}

export default function ({ data, parentElement }) {
  let view = views.get(parentElement);
  if (!view) views.set(parentElement, view = new Graph(parentElement));
  view.data = data;
  view.draw();
  return () => { view.resize.disconnect(); views.delete(parentElement); };
}

// petri — frontend SPA. Polls /api/state on a tight cadence and renders SVG.

const $  = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";

const PLACE_R       = 28;          // place radius
const TR_W          = 96;          // transition box width
const TR_H          = 44;          // transition box height
const POLL_LIVE_MS  = 250;
const POLL_AUTO_MS  = 120;

let liveState = null;        // last state snapshot from /api/state
let viewState = null;        // what we're rendering (live or scrubbed history frame)
let scrubSeq  = null;        // null = live; otherwise -1..events-1
let pollTimer = null;

// --------------------------------------------------------------------------- //
// Networking                                                                  //
// --------------------------------------------------------------------------- //

const api = {
  state:    ()                => fetch("/api/state").then(r => r.json()),
  fire:     (id, tokenIds)    => fetch("/api/fire", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ transition_id: id, token_ids: tokenIds }) }).then(r => r.json()),
  step:     ()                => fetch("/api/step", { method: "POST" }).then(r => r.json()),
  reset:    ()                => fetch("/api/reset", { method: "POST", headers: { "content-type": "application/json" }, body: "{}" }).then(r => r.json()),
  auto:     (enabled, ms)     => fetch("/api/auto", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ enabled, tick_ms: ms }) }).then(r => r.json()),
  sched:    (name)            => fetch("/api/scheduler", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ name }) }).then(r => r.json()),
  history:  (seq)             => fetch(`/api/history/${seq}`).then(r => r.json()),
  scenarios:()                => fetch("/api/scenarios").then(r => r.json()),
};

// --------------------------------------------------------------------------- //
// SVG helpers                                                                 //
// --------------------------------------------------------------------------- //

function el(tag, attrs = {}, kids = []) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === "text") node.textContent = v;
    else node.setAttribute(k, v);
  }
  for (const k of kids) node.appendChild(k);
  return node;
}

function clear(g) { while (g.firstChild) g.removeChild(g.firstChild); }

// --------------------------------------------------------------------------- //
// Render                                                                      //
// --------------------------------------------------------------------------- //

function render(state, mode /* "live" | "history" */) {
  const net = state.net || liveState?.net;
  if (!net) return;

  // marking can come from history frame OR from snapshot's net.places[].tokens
  const marking = mode === "history"
    ? state.marking
    : Object.fromEntries(net.places.map(p => [p.id, p.tokens]));

  const instances = state.instances || [];
  const enabledIds = new Set((state.enabled || []).map(e => e.transition_id));
  const runningByTr = new Map();
  const failedByTr  = new Set();
  for (const i of instances) {
    if (i.state === "running") runningByTr.set(i.transition_id, i);
    if (i.state === "failed")  failedByTr.add(i.transition_id);
  }

  // ---- arcs ---- //
  const arcsG = $("arcs"); clear(arcsG);
  for (const a of net.arcs) {
    const src = nodeAt(net, a.src);
    const dst = nodeAt(net, a.dst);
    if (!src || !dst) continue;
    const [x1, y1, x2, y2] = arcEndpoints(src, dst);
    const live = runningByTr.has(a.dst) || runningByTr.has(a.src) ||
                 enabledIds.has(a.dst);
    arcsG.appendChild(el("line", {
      x1, y1, x2, y2,
      class: "arc" + (live ? " live" : ""),
      "marker-end": "url(#arrow)",
    }));
  }

  // ---- places ---- //
  const placesG = $("places"); clear(placesG);
  for (const p of net.places) {
    const x = p.layout.x, y = p.layout.y;
    const toks = marking[p.id] || [];
    const g = el("g", { transform: `translate(${x},${y})` });
    g.appendChild(el("circle", {
      class: "place" + (toks.length ? " has-tokens" : ""),
      r: PLACE_R, cx: 0, cy: 0,
    }));
    g.appendChild(el("text", {
      class: "place-label", x: 0, y: PLACE_R + 14, text: p.label,
    }));
    // Render up to 3 tokens, then a count badge.
    const shown = toks.slice(0, 3);
    shown.forEach((tok, i) => {
      const angle = (i / Math.max(shown.length, 1)) * Math.PI * 2 - Math.PI / 2;
      const tx = shown.length === 1 ? 0 : Math.cos(angle) * 9;
      const ty = shown.length === 1 ? 0 : Math.sin(angle) * 9;
      const cls = "token" + (tok.resource_type ? ` resource ${tok.resource_type}` : "");
      g.appendChild(el("circle", { class: cls, cx: tx, cy: ty, r: 7 }));
      const label = (tok.resource_id || tok.data?.label || "").slice(0, 3);
      if (label) g.appendChild(el("text", { class: "token-label", x: tx, y: ty + 3, text: label }));
    });
    if (toks.length > 3) {
      g.appendChild(el("text", {
        class: "token-count", x: 0, y: 4, text: `${toks.length}`,
      }));
    }
    placesG.appendChild(g);
  }

  // ---- transitions ---- //
  const trG = $("transitions"); clear(trG);
  for (const t of net.transitions) {
    const x = t.layout.x, y = t.layout.y;
    const enabled = enabledIds.has(t.id);
    const running = runningByTr.get(t.id);
    const failed  = failedByTr.has(t.id);
    const cls = ["transition"];
    if (enabled && !running) cls.push("enabled");
    if (running) cls.push("running");
    if (failed)  cls.push("failed");
    const g = el("g", { transform: `translate(${x},${y})` });
    const rect = el("rect", {
      class: cls.join(" "),
      x: -TR_W / 2, y: -TR_H / 2, rx: 8, ry: 8,
      width: TR_W, height: TR_H,
    });
    if (enabled && !running && mode === "live") {
      rect.style.cursor = "pointer";
      rect.addEventListener("click", () => fireTransition(t.id));
    }
    g.appendChild(rect);
    g.appendChild(el("text", {
      class: "transition-label", x: 0, y: -2, text: t.label,
    }));
    if (running) {
      g.appendChild(el("text", {
        class: "transition-phase", x: 0, y: 12,
        text: `▸ ${running.phase_name} (${running.phase_remaining})`,
      }));
    } else {
      g.appendChild(el("text", {
        class: "transition-phase", x: 0, y: 12,
        text: t.phases.map(p => p.name).join(" → "),
      }));
    }
    trG.appendChild(g);
  }

  // ---- side panels ---- //
  const enabledList = $("enabledList"); enabledList.innerHTML = "";
  if (mode === "live") {
    for (const e of state.enabled || []) {
      const li = document.createElement("li");
      const t = net.transitions.find(x => x.id === e.transition_id);
      li.textContent = t?.label || e.transition_id;
      const small = document.createElement("small");
      small.style.color = "var(--muted)";
      small.style.marginLeft = "8px";
      small.textContent = `${e.bindings.length} binding${e.bindings.length > 1 ? "s" : ""}`;
      li.appendChild(small);
      li.addEventListener("click", () => fireTransition(e.transition_id));
      enabledList.appendChild(li);
    }
    if ((state.enabled || []).length === 0) {
      const li = document.createElement("li");
      li.style.borderLeftColor = "var(--muted)";
      li.style.color = "var(--muted)";
      li.textContent = "(nothing enabled)";
      enabledList.appendChild(li);
    }
  }

  const runningList = $("runningList"); runningList.innerHTML = "";
  for (const inst of instances) {
    if (inst.state === "done") continue;
    const t = net.transitions.find(x => x.id === inst.transition_id);
    const li = document.createElement("li");
    if (inst.state === "failed") li.classList.add("failed");
    li.innerHTML = `<strong>${t?.label || inst.transition_id}</strong>` +
      ` <span class="phase">${inst.phase_name || "…"} ${inst.phase_remaining ?? ""}</span>`;
    runningList.appendChild(li);
  }

  // ---- meta ---- //
  if (mode === "live") {
    $("tick").textContent    = state.tick;
    $("evCount").textContent = state.event_count;
    const scrub = $("scrub");
    scrub.max = Math.max(-1, state.event_count - 1);
    if (scrubSeq === null) {
      scrub.value = scrub.max;
      $("scrubLabel").textContent = "live";
    }
    // sync auto button
    $("btnAuto").textContent = state.auto ? "Auto ⏸" : "Auto ▶";
    $("btnAuto").classList.toggle("primary", !state.auto);
    $("scheduler").value = state.scheduler;
    $("scenarioName").textContent = state.scenario;
  }
}

function nodeAt(net, id) {
  return net.places.find(p => p.id === id) || net.transitions.find(t => t.id === id);
}

function arcEndpoints(src, dst) {
  // src/dst are place or transition (have .layout). Compute boundary points.
  const x1 = src.layout.x, y1 = src.layout.y;
  const x2 = dst.layout.x, y2 = dst.layout.y;
  const dx = x2 - x1, dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len, uy = dy / len;
  const r1 = "phases" in src ? Math.max(TR_W, TR_H) / 2 : PLACE_R + 1;
  const r2 = "phases" in dst ? Math.max(TR_W, TR_H) / 2 : PLACE_R + 1;
  // Rect-aware shrink (rough): use bounding distance for transitions.
  const sx1 = x1 + ux * (("phases" in src) ? clipRect(ux, uy, TR_W, TR_H) : r1);
  const sy1 = y1 + uy * (("phases" in src) ? clipRect(ux, uy, TR_W, TR_H) : r1);
  const sx2 = x2 - ux * (("phases" in dst) ? clipRect(ux, uy, TR_W, TR_H) : r2);
  const sy2 = y2 - uy * (("phases" in dst) ? clipRect(ux, uy, TR_W, TR_H) : r2);
  return [sx1, sy1, sx2, sy2];
}

function clipRect(ux, uy, w, h) {
  // distance from rect center to edge along (ux,uy)
  const tx = Math.abs(ux) < 1e-6 ? Infinity : (w / 2) / Math.abs(ux);
  const ty = Math.abs(uy) < 1e-6 ? Infinity : (h / 2) / Math.abs(uy);
  return Math.min(tx, ty);
}

// --------------------------------------------------------------------------- //
// Actions                                                                     //
// --------------------------------------------------------------------------- //

async function fireTransition(id) {
  if (scrubSeq !== null) return;            // ignore in scrub mode
  try {
    liveState = (await api.fire(id)).state;
    render(liveState, "live");
  } catch (e) { console.warn(e); }
}

async function poll() {
  try {
    liveState = await api.state();
    if (scrubSeq === null) render(liveState, "live");
    else render(viewState, "history");      // keep meta in sync with live
  } catch (e) { /* ignore transient */ }
  pollTimer = setTimeout(poll, liveState?.auto ? POLL_AUTO_MS : POLL_LIVE_MS);
}

async function loadHistory(seq) {
  const max = (liveState?.event_count ?? 0) - 1;
  if (seq >= max) {                         // back to live
    scrubSeq = null;
    $("scrubLabel").textContent = "live";
    render(liveState, "live");
    return;
  }
  scrubSeq = seq;
  viewState = await api.history(seq);
  $("scrubLabel").textContent = seq < 0 ? "initial" : `event #${seq}`;
  // merge in net structure for rendering
  viewState.net = liveState.net;
  viewState.enabled = [];
  render(viewState, "history");
}

// --------------------------------------------------------------------------- //
// Wiring                                                                      //
// --------------------------------------------------------------------------- //

$("btnStep").addEventListener("click", async () => { await api.step(); });
$("btnReset").addEventListener("click", async () => { await api.reset(); scrubSeq = null; });
$("btnAuto").addEventListener("click", async () => {
  const enabled = !(liveState?.auto);
  await api.auto(enabled, parseInt($("tickMs").value, 10));
});
$("btnLive").addEventListener("click", () => loadHistory(Infinity));
$("scheduler").addEventListener("change", (e) => api.sched(e.target.value));
$("tickMs").addEventListener("input", (e) => {
  $("tickMsLabel").textContent = `${e.target.value}ms`;
});
$("tickMs").addEventListener("change", (e) => {
  if (liveState?.auto) api.auto(true, parseInt(e.target.value, 10));
});
$("scrub").addEventListener("input", (e) => loadHistory(parseInt(e.target.value, 10)));

poll();

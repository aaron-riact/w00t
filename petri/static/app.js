// petri — SSE-driven SPA. State arrives push-style on /api/stream; we
// render whatever marking is current and also let the user scrub history
// via the events panel or the bottom slider.
//
// Conceptual flow:
//   liveState    ← latest snapshot from SSE
//   scrubFrame   ← null = live, otherwise a history frame index
//   viewState    ← what we actually render (live or a frozen history frame)
//   editMode     ← drag places/transitions; on exit we POST /api/layout
//
// Clicks on SVG nodes are handled via event delegation on <svg id="graph">
// so they never get lost when the SVG is re-rendered.  A soft 150 ms
// debounce prevents duplicate fire requests without a hard lockout.

import {
  nodeOf, markingFor, macroChildIds, macroOf, isArcHidden, closedOwners,
} from "./net-index.js";
import { activityIndex, macroHasActive } from "./activity-index.js";
import { setAttrIfChanged } from "./set-attr.js";
import { freshTransient } from "./transient.js";
import { buildPalette, centre, containment, inkOn, BY_PRODUCT, PART_KINDS } from "./palette.js";
import { tokenLayout } from "./token-layout.js";
import { renderKeyedList } from "./keyed-list.js";
import {
  eventWords, moveDuration, predicateWords, reasonWords, shortName, termWords, waysWords,
} from "./words.js";
import { followSchedule } from "./schedule.js";

const $  = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";

const PLACE_R = 28;
const MERGE_R = 28;
const TR_W    = 96;
const TR_H    = 44;

// --------------------------------------------------------------------------- //
// State                                                                       //
// --------------------------------------------------------------------------- //

const state = {
  live: null,        // last snapshot from SSE
  scrubFrame: null,  // null | int  (0 = initial, N = after event #(N-1))
  example: null,     // null | {frame, title} — a state from the workflow report, drawn instead of live
  safety: null,      // null | {key, summary} — the workflow report for scenario+workflow `key`
  selection: null,   // {kind:"place"|"transition"|"resource", id} | null
  resState: 1,      // 0=all, 1=resources no returns, 2=part flow only
  editMode: false,
  pendingLayout: null, // {[id]: {x,y}} accumulated during edit, flushed on exit
  _svgBuilt: false,   // true once the static SVG structure has been created
  _sseConnected: false,
  sessionId: null,    // backend Session id — changes when the server restarts
  scenarios: {},
  transient: freshTransient(), // everything that dies on reset — see transient.js
  palette: buildPalette(null), // token colours, rebuilt from the live snapshot each render
  // Rings by default: each resource a ring around what it holds, so a part
  // in a gripper shows the part's name; a viewer who turned them off keeps that.
  rings: readPref("petri.rings") !== "0",
  closed: null,      // Set of group ids drawn closed, as one box; null = the default (subnets)
  view: null,        // {owner, boxes} — which closed box each node is drawn in, this render
};

// --------------------------------------------------------------------------- //
// Networking                                                                  //
// --------------------------------------------------------------------------- //

const _post = async (url, body) => {
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  if (!res.ok) {
    // FastAPI answers {"detail": "..."}: the sentence is what a person reads.
    const text = await res.text().catch(() => "");
    let msg = text || "request failed";
    try {
      const { detail } = JSON.parse(text);
      if (typeof detail === "string") msg = detail;
    } catch { /* not JSON: show it as it came */ }
    throw new Error(msg);
  }
  return res.json();
};

const api = {
  fire:     (id)               => _post("/api/fire", { transition_id: id }),
  tick:     ()                 => _post("/api/tick"),
  step:     ()                 => _post("/api/step"),
  reset:    (scenario)         => _post("/api/reset", scenario ? { scenario } : {}),
  pump:     (body)             => _post("/api/auto", body),  // legacy path, new body shape
  sched:    (name)             => _post("/api/scheduler", { name }),
  manual:   (resource_id, m)   => _post("/api/manual-resource", { resource_id, manual: m }),
  goalOverride:(on)            => _post("/api/goal-override", { goal_override: on }),
  layout:   (layouts)          => _post("/api/layout", { layouts }),
  complete: (instance_id)      => _post(`/api/complete-phase/${encodeURIComponent(instance_id)}`),
  returnTokens:(instance_id)   => _post(`/api/return-tokens/${encodeURIComponent(instance_id)}`),
  history:  (seq)              => fetch(`/api/history/${seq}`).then(r => r.json()),
  safety:   ()                 => fetch("/api/safety").then(r => r.ok ? r.json() : null),
  workflows:(scenario)         => fetch(`/api/workflows?scenario=${encodeURIComponent(scenario)}`)
                                    .then(r => r.ok ? r.json() : { workflows: [] }),
  events:   ()                 => fetch("/api/events").then(r => r.json()),
  scenarios:()                 => fetch("/api/scenarios").then(r => r.json()),
};

// --------------------------------------------------------------------------- //
// Flash notification (transient toast)                                        //
// --------------------------------------------------------------------------- //

const _toast = document.createElement("div");
_toast.id = "toast";
document.body.appendChild(_toast);

function flash(msg, kind = "") {
  _toast.textContent = msg;
  _toast.className = kind;
  _toast.classList.add("show");
  clearTimeout(_toast._timer);
  _toast._timer = setTimeout(() => _toast.classList.remove("show"), 2500);
}

// --------------------------------------------------------------------------- //
// SVG helpers                                                                 //
// --------------------------------------------------------------------------- //

// Per-viewer display preferences. Storage can be missing or refuse (private
// windows, blocked site data); the page then simply starts from the default.
function readPref(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function writePref(key, value) {
  try { localStorage.setItem(key, value); } catch { /* keep the in-memory value */ }
}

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

// Row and details buttons act on the live engine — on a specific instance
// or binding. While scrubbing, the rows show a past frame: an instance
// there may be long gone, or live in another phase, so nothing acts.
function canAct() {
  return state._sseConnected && state.scrubFrame === null && state.example === null;
}

function _updateButtonStates() {
  const disabled = !state._sseConnected;
  for (const id of ["btnTick", "btnStep", "btnRun", "btnAuto", "btnReset"]) {
    $(id).disabled = disabled;
  }
  $("scheduler").disabled = disabled;
  $("scenarioPicker").disabled = disabled;
  for (const btn of document.querySelectorAll(".firelist button, #detailsBody .actions button")) {
    btn.disabled = !canAct() || btn.dataset.deviceOwned === "1" || btn.dataset.blocked === "1";
  }
}

// --------------------------------------------------------------------------- //
// Rendering                                                                   //
// --------------------------------------------------------------------------- //

function viewState() {
  // What we actually render: either the live snapshot or a history frame
  // overlaid onto the last known net structure. History frames carry only
  // marking + instances + tick — we splice in the structural net for layout.
  // An example from the workflow report is drawn like a history frame: it
  // is a state, not the live one, and nothing can be done to it.
  if (state.example && state.live) {
    const f = state.example.frame;
    return {
      ...state.live,
      tick: f.tick,
      instances: f.instances || [],   // a rhythm frame shows what is under way
      enabled: f.enabled || [],
      blocked: f.blocked || {},
      needs: null,       // what moves wait for is known for the live cell only
      // A state, not the cell's next step — except a step of This run,
      // whose move is the one that starts there.
      next: state.example.next
        ? { transition: state.example.next, among: [state.example.next], by: "schedule",
            why: "the move This run starts at this tick" }
        : null,
      _historyMarking: f.marking,
      _scrubbed: true,
    };
  }
  if (state.scrubFrame === null) return state.live;
  const live = state.live;
  if (!live || !state._historyFrame) return live;
  const f = state._historyFrame;
  return {
    ...live,
    tick: f.tick,
    instances: f.instances || [],
    enabled: f.enabled || [],
    blocked: {},       // frames do not record what a workflow blocked
    needs: null,       // nor what each move waited for
    next: null,        // nor what the pump would have fired next
    _historyMarking: f.marking,
    _scrubbed: true,
  };
}

// --------------------------------------------------------------------------- //
// Arc-pulse animation — driven directly from snapshot events                  //
// --------------------------------------------------------------------------- //

// Drop everything that derives from a specific engine generation — event
// log, animations, SVG structure, selection. Called when the scenario
// changes and when a backend restart is detected, so the next snapshot
// renders fresh instead of diffing against a stale generation.
function _resetTransientView() {
  state.selection = null;
  state.scrubFrame = null;
  state.example = null;
  // Replace the whole transient object: event-log accumulation, token/arc
  // animations, and device standing-state memory (TCP chips, held "done"
  // bars) must not survive a reset from the old run.
  state.transient = freshTransient();
  state._svgBuilt = false;
  state.closed = null;
}

function _isArcHidden(arc) {
  return isArcHidden(arc, state.resState);
}

function _pulseFromEvents(s) {
  if (s.event_count === 0 || state.transient.lastEventSeq >= s.event_count) {
    state.transient.lastEventSeq = -1;
    state.transient.pendingHeld.clear();
    state.transient.pendingProduced.clear();
  }
  for (const ev of (s.events || [])) {
    if (ev.seq <= state.transient.lastEventSeq) continue;
    state.transient.lastEventSeq = ev.seq;
    if (ev.seq > state.transient.accumulatedMaxSeq) {
      state.transient.accumulatedEvents.push(ev);
      state.transient.accumulatedMaxSeq = ev.seq;
    }
    if (ev.type === "transition_fired") {
      // Same composite shape as the held token, so the animated token and
      // the eventual held token are visually identical.
      const animTok = synthComposite(
        ev.payload.consumed, `anim:${ev.payload.instance_id}`);
      state.transient.pendingHeld.add(ev.payload.instance_id);
      let arcCount = 0;
      const done = () => {
        if (--arcCount > 0) return;
        state.transient.pendingHeld.delete(ev.payload.instance_id);
        render();
      };
      const animate = (arc, tok, cb) => {
        if (animateTokenAlongArc(arc, tok, s, cb)) arcCount++;
      };
      // Map child transitions to their parent macro for arc lookup
      const firedMacro = macroOf(s.net, ev.payload.transition_id);
      const dstId = firedMacro || ev.payload.transition_id;
      for (const arc of s.net.arcs) {
        if (arc.dst === dstId && arc.kind === "in" && !_isArcHidden(arc)) {
          pulseArc(arc);
          animate(arc, animTok, done);
          if (s.net.merges?.some(m => m.id === arc.src)) {
            for (const inner of s.net.arcs) {
              if (inner.dst === arc.src && inner.kind === "merge_in") {
                pulseArc(inner);
                animate(inner, animTok, done);
              }
            }
          }
        }
      }
      if (arcCount === 0) { state.transient.pendingHeld.delete(ev.payload.instance_id); }
    } else if (ev.type === "transition_completed") {
      const produced = ev.payload.produced || [];
      const producedPlaces = new Set(produced.map(p => p.place));
      for (const p of produced) {
        if (!state.transient.pendingProduced.has(p.place)) state.transient.pendingProduced.set(p.place, new Set());
        state.transient.pendingProduced.get(p.place).add(p.token.id);
      }
      const firedMacro = macroOf(s.net, ev.payload.transition_id);
      const srcId = firedMacro || ev.payload.transition_id;
      const animated = new Set();
      for (const arc of s.net.arcs) {
        if (arc.src === srcId && arc.kind === "out"
            && producedPlaces.has(arc.dst) && !_isArcHidden(arc)) {
          pulseArc(arc);
          const prod = produced.find(p => p.place === arc.dst);
          if (!prod) continue;
          animated.add(prod.token.id);
          const placeId = prod.place;
          const tokId = prod.token.id;
          const done = () => {
            const set = state.transient.pendingProduced.get(placeId);
            if (set) {
              set.delete(tokId);
              if (set.size === 0) state.transient.pendingProduced.delete(placeId);
            }
            render();
          };
          if (!animateTokenAlongArc(arc, prod.token, s, done)) done();
        }
      }
      // Tokens whose out-arc cannot animate (hidden returns, zero-length arcs)
      // never get a done() — release them now so they are not stuck hidden.
      for (const p of produced) {
        if (animated.has(p.token.id)) continue;
        const set = state.transient.pendingProduced.get(p.place);
        if (set) {
          set.delete(p.token.id);
          if (set.size === 0) state.transient.pendingProduced.delete(p.place);
        }
      }
    }
  }
}

function render() {
  const s = viewState();
  if (!s || !s.net) return;
  // From the live snapshot even when showing a past frame or an example: its
  // resource types never change, so neither does any type's colour.
  state.palette = buildPalette(state.live || s);
  if (!s._scrubbed && state.live) {
    _pulseFromEvents(s);
    if (state.transient.accumulatedEvents.length < s.event_count && !state.transient.bootstrapping) {
      console.warn("event log gap", { have: state.transient.accumulatedEvents.length, want: s.event_count });
      state.transient.bootstrapping = true;
      api.events().then(r => {
        state.transient.accumulatedEvents = r.events;
        state.transient.accumulatedMaxSeq = r.count - 1;
        state.transient.bootstrapping = false;
        render();
      }).catch(() => { state.transient.bootstrapping = false; });
    }
  } else if (s._scrubbed) {
    state.transient.lastEventSeq = -1;
    state.transient.pendingHeld.clear();
    state.transient.pendingProduced.clear();
  }
  const fresh = !state._svgBuilt;
  if (fresh) {
    clear($("arcs")); clear($("places")); clear($("transitions")); clear($("merges")); clear($("macros")); clear($("groups"));
    _buildArcs(s);
    _buildPlaces(s);
    _buildMerges(s);
    _buildTransitions(s);
    _buildMacroTransitions(s);
    _buildGroups(s);
    state._svgBuilt = true;
  }
  if (!state.closed) {
    state.closed = new Set((s.net.groups || []).filter(g => g.subnet).map(g => g.id));
  }
  state.view = closedView(s);
  const act = activityIndex(s);
  _updateArcs(s, act);
  _updatePlaces(s);
  _updateMerges(s);
  _updateTransitions(s, act);
  _updateMacroTransitions(s, act);
  _updateGroups(s, act);
  renderSidebar(s);
  if (fresh) fitView();    // after the legend is filled: the net fits above it
  renderMeta(s);
  _updateButtonStates();
}

// The view is whatever the net occupies, labels and group boxes included,
// so no node sits off screen however far the layout reaches. Refitted when
// the graph is built and after a drag — never during one, or the node
// would slide away from the cursor.
// The open legend covers the panel's bottom, so the net fits above it.
const VIEW_MARGIN = 30;
function fitView() {
  const svg = $("graph");
  const b = svg.getBBox();
  if (!b.width || !b.height) return;
  const m = VIEW_MARGIN;
  const w = b.width + 2 * m, h = b.height + 2 * m;
  const W = svg.clientWidth || w, H = svg.clientHeight || h;
  const legend = $("legend");
  const reserve = legend.open ? legend.offsetHeight + 16 : 0;
  const scale = Math.max(w / W, h / Math.max(H / 3, H - reserve));
  svg.setAttribute("viewBox",
    `${b.x - m - (W * scale - w) / 2} ${b.y - m} ${W * scale} ${H * scale}`);
}

// A closed group is drawn as one box, the size of a macro box, where its
// contents would be; every node inside it is hidden and its arcs end at
// the box. An arc between two nodes in the same box is not drawn.
function closedView(s) {
  const owner = closedOwners(s.net, state.closed);
  const boxes = new Map();
  for (const gid of new Set(owner.values())) {
    const g = (s.net.groups || []).find(gr => gr.id === gid);
    const b = computeGroupBounds(g, s);
    boxes.set(gid, { id: gid, children: g.children,
                     layout: { x: b.x + b.w / 2, y: b.y + b.h / 2 } });
  }
  return { owner, boxes };
}

// Where a node is drawn: itself, or the closed box it is inside.
function drawnNode(net, id) {
  const gid = state.view?.owner.get(id);
  return gid ? state.view.boxes.get(gid) : nodeOf(net, id);
}

// Both ends inside the same closed box: nothing to draw between them.
function arcInsideBox(arc) {
  const gid = state.view?.owner.get(arc.src);
  return !!gid && gid === state.view.owner.get(arc.dst);
}

function showNode(g, shown) {
  setAttrIfChanged(g, "display", shown ? "inline" : "none");
}

function pulseArc(arc) {
  if (arcInsideBox(arc)) return;
  const src = drawnNode(state.live.net, arc.src);
  const dst = drawnNode(state.live.net, arc.dst);
  if (!src || !dst) return;
  const [x1, y1, x2, y2] = arcEndpoints(src, dst);
  const len = Math.hypot(x2 - x1, y2 - y1);
  if (len < 1) return;
  const line = document.createElementNS(SVG_NS, "line");
  line.setAttribute("x1", x1); line.setAttribute("y1", y1);
  line.setAttribute("x2", x2); line.setAttribute("y2", y2);
  line.setAttribute("stroke", "var(--pink)");
  line.setAttribute("stroke-width", "3");
  line.setAttribute("fill", "none");
  line.style.strokeDasharray = len;
  line.style.strokeDashoffset = len;
  line.style.pointerEvents = "none";
  $("arcs").appendChild(line);
  requestAnimationFrame(() => {
    line.style.transition = "stroke-dashoffset 0.4s ease-in, opacity 0.3s ease-in 0.25s";
    line.style.strokeDashoffset = "0";
    line.style.opacity = "0";
  });
  line.addEventListener("transitionend", () => line.remove());
}

function animateTokenAlongArc(arc, tokData, s, onDone) {
  if (arcInsideBox(arc)) return false;
  const src = drawnNode(s.net, arc.src);
  const dst = drawnNode(s.net, arc.dst);
  if (!src || !dst) return false;
  const [x1, y1, x2, y2] = arcEndpoints(src, dst);
  const len = Math.hypot(x2 - x1, y2 - y1);
  if (len < 1) return false;
  const g = document.createElementNS(SVG_NS, "g");
  drawSingleToken(g, tokData, 0, 0, 9);
  g.setAttribute("transform", `translate(${x1},${y1})`);
  $("arcs").appendChild(g);
  const dur = 400;
  const t0 = performance.now();
  (function frame(now) {
    const t = Math.min((now - t0) / dur, 1);
    const e = t < 0.5 ? 2 * t * t : -1 + (4 - 2 * t) * t;
    g.setAttribute("transform", `translate(${x1 + (x2 - x1) * e},${y1 + (y2 - y1) * e})`);
    if (t < 1) requestAnimationFrame(frame); else { g.remove(); if (onDone) onDone(); }
  })(t0);
  return true;
}

function _buildArcs(s) {
  const arcsG = $("arcs");
  arcsG._lines = new Map();      // arc index -> line element
  arcsG._ageLabels = new Map();  // arc index -> "≥N" text element
  arcsG._guardLabels = new Map();// arc index -> guard text element
  s.net.arcs.forEach((a, i) => {
    const src = nodeOf(s.net, a.src);
    const dst = nodeOf(s.net, a.dst);
    if (!src || !dst) return;
    const [x1, y1, x2, y2] = arcEndpoints(src, dst);
    const isMergeIn = a.kind === "merge_in";
    // A condition's test takes no token: a read arc, or an inhibitor for `!place`.
    const test = a.kind === "read" || a.kind === "inhibit" ? ` ${a.kind}` : "";
    const cls = (isMergeIn ? "arc merge-in"
      : a.is_return ? "arc resource return"
      : a.is_resource ? "arc resource"
      : "arc") + test;
    const marker = a.kind === "inhibit" ? "url(#inhibit)"
      : a.is_return ? "url(#arrow-return)" : "url(#arrow)";
    arcsG._lines.set(i, el("line", {
      x1, y1, x2, y2, class: cls,
      "marker-end": marker,
    }));
    if (a.min_age) {
      const lx = x1 + (x2 - x1) * 0.65;
      const ly = y1 + (y2 - y1) * 0.65 - 6;
      arcsG._ageLabels.set(i, el("text", {
        class: "arc-label age-label", x: lx, y: ly, text: `≥${a.min_age}`,
      }));
    }
    if (a.guard) {
      const lx = x1 + (x2 - x1) * 0.35;
      const ly = y1 + (y2 - y1) * 0.35 + 6;
      arcsG._guardLabels.set(i, el("text", {
        class: "arc-label guard-label", x: lx, y: ly, text: a.guard,
      }));
    }
  });
  for (const el of [arcsG._lines, arcsG._ageLabels, arcsG._guardLabels]) {
    for (const node of el.values()) arcsG.appendChild(node);
  }
}

function _updateArcs(s, act) {
  const arcsG = $("arcs");
  const placesG = $("places");
  arcsG.classList.toggle("hide-returns", state.resState >= 1);
  arcsG.classList.toggle("hide-resources", state.resState >= 2);
  placesG.classList.toggle("hide-resources", state.resState >= 2);

  const macroChildren = new Map();
  for (const m of (s.net.macro_transitions || [])) {
    macroChildren.set(m.id, new Set(m.children));
  }
  const macroChildrenActive = (id) =>
    macroHasActive({ children: macroChildren.get(id) || [] }, act);

  s.net.arcs.forEach((a, i) => {
    const src = drawnNode(s.net, a.src);
    const dst = drawnNode(s.net, a.dst);
    if (!src || !dst) return;
    const shown = !arcInsideBox(a);
    for (const m of [arcsG._lines, arcsG._ageLabels, arcsG._guardLabels]) {
      if (m.get(i)) showNode(m.get(i), shown);
    }
    if (!shown) return;
    const [x1, y1, x2, y2] = arcEndpoints(src, dst);
    const live = act.runningSet.has(a.dst) || act.runningSet.has(a.src)
      || act.enabledSet.has(a.dst)
      || macroChildrenActive(a.dst) || macroChildrenActive(a.src);
    const line = arcsG._lines.get(i);
    if (!line) return;
    setAttrIfChanged(line, "x1", x1); setAttrIfChanged(line, "y1", y1);
    setAttrIfChanged(line, "x2", x2); setAttrIfChanged(line, "y2", y2);
    line.classList.toggle("live", live);
    // Label positions follow the arc.
    if (a.min_age) {
      const lbl = arcsG._ageLabels.get(i);
      if (lbl) {
        setAttrIfChanged(lbl, "x", x1 + (x2 - x1) * 0.65);
        setAttrIfChanged(lbl, "y", y1 + (y2 - y1) * 0.65 - 6);
      }
    }
    if (a.guard) {
      const lbl = arcsG._guardLabels.get(i);
      if (lbl) {
        setAttrIfChanged(lbl, "x", x1 + (x2 - x1) * 0.35);
        setAttrIfChanged(lbl, "y", y1 + (y2 - y1) * 0.35 + 6);
      }
    }
  });
}

function _buildPlaces(s) {
  const placesG = $("places");
  placesG._byId = new Map();
  for (const p of s.net.places) {
    const g = el("g", {
      transform: `translate(${p.layout.x},${p.layout.y})`,
      "data-id": p.id, "data-kind": "place",
    });
    if (p.resource_pool) g.dataset.resource = "";
    g.classList.add("node");
    g.appendChild(el("circle", {
      class: "place", r: PLACE_R, cx: 0, cy: 0,
    }));
    g.appendChild(el("text", {
      class: "place-label", x: 0, y: PLACE_R + 14, text: p.label,
    }));
    g.appendChild(el("g", { class: "place-tokens" }));
    placesG._byId.set(p.id, g);
    placesG.appendChild(g);
  }
}

function _updatePlaces(s) {
  const placesG = $("places");
  const maxMinAge = new Map();
  for (const a of s.net.arcs) {
    if (a.kind === "in" && a.min_age) {
      maxMinAge.set(a.src, Math.max(maxMinAge.get(a.src) || 0, a.min_age));
    }
  }
  for (const p of s.net.places) {
    const g = placesG._byId.get(p.id);
    if (!g) continue;
    showNode(g, !state.view.owner.has(p.id));
    setAttrIfChanged(g, "transform", `translate(${p.layout.x},${p.layout.y})`);
    const toks = markingFor(s, p.id);
    const pendingIds = state.transient.pendingProduced.get(p.id);
    const shown = pendingIds ? toks.filter(t => !pendingIds.has(t.id)) : toks;
    const selected = state.selection?.kind === "place" && state.selection.id === p.id;
    const circle = g.querySelector("circle");
    const cls = ["place"];
    if (shown.length) cls.push("has-tokens");
    if (selected) cls.push("selected");
    circle.setAttribute("class", cls.join(" "));
    const tokenG = g.querySelector(".place-tokens");
    clear(tokenG);
    drawTokensInside(tokenG, shown, PLACE_R - 3, maxMinAge.get(p.id) || 0);
  }
}

function mergeMarkingFor(s, mergeId) {
  // Merge markings come from s.merge_marking (computed by the engine)
  // or from _historyMarking during scrub (which includes merge markings
  // in the marking map).
  if (s._historyMarking) return s._historyMarking[mergeId] || [];
  return (s.merge_marking && s.merge_marking[mergeId]) || [];
}


function _buildMerges(s) {
  const mergesG = $("merges");
  mergesG._byId = new Map();
  for (const m of (s.net.merges || [])) {
    const g = el("g", {
      transform: `translate(${m.layout.x},${m.layout.y})`,
      "data-id": m.id, "data-kind": "merge",
    });
    g.classList.add("node");
    // Diamond shape: rotated square.
    const r = MERGE_R;
    const d = `M0,-${r} L${r},0 L0,${r} L-${r},0 Z`;
    g.appendChild(el("path", { class: "merge", d }));
    g.appendChild(el("text", {
      class: "merge-label", x: 0, y: MERGE_R + 14, text: m.label,
    }));
    g.appendChild(el("g", { class: "merge-tokens" }));
    mergesG._byId.set(m.id, g);
    mergesG.appendChild(g);
  }
}


function _updateMerges(s) {
  const mergesG = $("merges");
  if (!mergesG) return;
  for (const m of (s.net.merges || [])) {
    const g = mergesG._byId.get(m.id);
    if (!g) continue;
    showNode(g, !state.view.owner.has(m.id));
    setAttrIfChanged(g, "transform", `translate(${m.layout.x},${m.layout.y})`);
    const toks = mergeMarkingFor(s, m.id);
    const selected = state.selection?.kind === "merge" && state.selection.id === m.id;
    const path = g.querySelector(".merge");
    const cls = ["merge"];
    if (toks.length) cls.push("has-tokens");
    if (selected) cls.push("selected");
    path.setAttribute("class", cls.join(" "));
    const tokenG = g.querySelector(".merge-tokens");
    clear(tokenG);
    drawTokensInside(tokenG, toks, MERGE_R - 3);
  }
}


function _buildTransitions(s) {
  const childTids = macroChildIds(s.net);
  const trG = $("transitions");
  trG._byId = new Map();
  for (const t of s.net.transitions) {
    if (childTids.has(t.id)) continue;
    const g = el("g", {
      transform: `translate(${t.layout.x},${t.layout.y})`,
      "data-id": t.id, "data-kind": "transition",
    });
    g.classList.add("node");
    g.appendChild(el("rect", {
      class: "transition-bg",
      x: -TR_W / 2, y: -TR_H / 2, rx: 8, ry: 8,
      width: TR_W, height: TR_H,
    }));
    g.appendChild(el("rect", {
      class: "transition",
      x: -TR_W / 2, y: -TR_H / 2, rx: 8, ry: 8,
      width: TR_W, height: TR_H,
    }));
    g.appendChild(el("text", {
      class: "transition-label", x: 0, y: -2,
    }));
    g.appendChild(el("text", {
      class: "transition-phase", x: 0, y: 12,
    }));
    g.appendChild(el("g", { class: "transition-dynamic" }));
    trG._byId.set(t.id, g);
    trG.appendChild(g);
  }
}

function _updateTransitions(s, act) {
  const trG = $("transitions");
  const childTids = macroChildIds(s.net);

  for (const t of s.net.transitions) {
    if (childTids.has(t.id)) continue;
    const g = trG._byId.get(t.id);
    if (!g) continue;
    showNode(g, !state.view.owner.has(t.id));
    setAttrIfChanged(g, "transform", `translate(${t.layout.x},${t.layout.y})`);

    const insts = act.runningByTr.get(t.id) || [];
    const inst = insts[0];
    const enabled = act.isEnabled(t.id);
    const failed  = act.failedSet.has(t.id);
    const manualPending = inst && instManual(inst) && inst.phase_remaining < 0;

    const cls = ["transition"];
    if (enabled)        cls.push("enabled");
    if (act.isBlocked(t.id)) cls.push("blocked");
    if (act.isNext(t.id))    cls.push("next");
    if (act.isCandidate(t.id)) cls.push("candidate");
    if (inst)           cls.push("running");
    if (failed)         cls.push("failed");
    if (manualPending)  cls.push("manual-pending");
    if (state.selection?.kind === "transition" && state.selection.id === t.id)
      cls.push("selected");
    const rects = g.querySelectorAll("rect");
    rects[0].setAttribute("class", "transition-bg " + cls.join(" "));
    rects[1].setAttribute("class", "transition-tint " + cls.join(" "));

    g.querySelector(".transition-label").textContent = t.label;
    g.querySelector(".transition-phase").textContent = inst
      ? `▸ ${inst.phase_name} ${instPhaseLabel(inst)}`
            + (insts.length > 1 ? ` ×${insts.length}` : "")
      : moveDuration(t);

    // Replace dynamic content (progress bars + held tokens).
    const dyn = g.querySelector(".transition-dynamic");
    clear(dyn);
    if (insts.length > 0) {
      const barH = 2.2, gap = 1.2;
      const barW = TR_W - 12;
      const totalH = insts.length * (barH + gap) - gap;
      const baseY = TR_H / 2 - totalH - 3;
      insts.forEach((i, idx) => {
        const isManual = instManual(i);
        const frac = instFrac(i);
        const yOff = baseY + idx * (barH + gap);
        dyn.appendChild(el("rect", {
          class: "tr-progress-bg",
          x: -barW / 2, y: yOff, width: barW, height: barH, rx: 1,
        }));
        dyn.appendChild(el("rect", {
          class: "tr-progress-bar" + (isManual ? " manual" : "") + (i.phase_command ? " device" : ""),
          x: -barW / 2, y: yOff, width: barW * frac, height: barH, rx: 1,
        }));
      });

      const HELD_R = 9;
      const gapH   = 4;
      const stride = HELD_R * 2 + gapH;
      const totalW = insts.length * stride - gapH;
      const baseX  = -totalW / 2 + HELD_R;
      const heldY  = -TR_H / 2 - HELD_R - 4;
      insts.forEach((i, idx) => {
        const cx = baseX + idx * stride;
        if (!state.transient.pendingHeld.has(i.id)) {
          drawSingleToken(dyn, synthHeldComposite(i), cx, heldY, HELD_R);
        }
      });
    }
  }
}

// Draw up to 4 tokens inside a circular region of the given radius, each as
// large as fits (token-layout.js). `ageScale` (>0) enables a per-token age
// ring proportional to age vs the largest min_age guard at the place.
function drawTokensInside(g, toks, radius, ageScale = 0) {
  if (!toks || toks.length === 0) return;
  const shown = toks.slice(0, 4);
  tokenLayout(shown.length, radius).forEach(({ x, y, r }, i) => {
    drawSingleToken(g, shown[i], x, y, r, ageScale);
  });
  if (toks.length > shown.length) {
    g.appendChild(el("text", {
      class: "token-count", x: 0, y: 4,
      text: `+${toks.length - shown.length}`,
    }));
  }
}

// --------------------------------------------------------------------------- //
// Groups (visual-only containers)                                             //
// --------------------------------------------------------------------------- //

function _buildGroups(s) {
  const groupsG = $("groups");
  groupsG._byId = new Map();
  for (const g of (s.net.groups || [])) {
    const vis = el("rect", { class: "group-box", "data-id": g.id });
    const hit = el("rect", {
      class: "group-hit node",
      "data-id": g.id, "data-kind": "group",
    });
    // The label opens and closes the group.
    const lbl = el("text", { class: "group-label", "data-id": g.id, "data-kind": "group-toggle" });
    const toks = el("g", { class: "group-tokens" });
    const status = el("text", { class: "group-status" });
    groupsG._byId.set(g.id, { vis, hit, lbl, toks, status });
    for (const e of [vis, hit, lbl, toks, status]) groupsG.appendChild(e);
  }
}

function _updateGroups(s, act) {
  const groupsG = $("groups");
  for (const g of (s.net.groups || [])) {
    const { vis, hit, lbl, toks, status } = groupsG._byId.get(g.id) || {};
    if (!hit) continue;
    const inBox = state.view.owner.has(g.id);        // inside another closed group
    for (const e of [vis, hit, lbl, toks, status]) showNode(e, !inBox);
    const closed = !inBox && state.view.boxes.has(g.id);
    lbl.textContent = `${closed ? "▸" : "▾"} ${g.label || g.id}`;
    vis.classList.toggle("closed", closed);
    hit.classList.toggle("closed", closed);
    clear(toks);
    status.textContent = "";
    if (closed) {
      _updateClosedGroup(s, act, g, { vis, hit, lbl, toks, status });
      continue;
    }
    for (const c of ["has-enabled", "next", "blocked", "running"]) vis.classList.remove(c);
    const bounds = computeGroupBounds(g, s);
    for (const rect of [vis, hit]) {
      if (!rect) continue;
      setAttrIfChanged(rect, "x", bounds.x);
      setAttrIfChanged(rect, "y", bounds.y);
      setAttrIfChanged(rect, "width", bounds.w);
      setAttrIfChanged(rect, "height", bounds.h);
    }
    vis.classList.toggle("selected",
      state.selection?.kind === "group" && state.selection.id === g.id);
    if (lbl) {
      // Above the box: inside it, the name sat under the nodes at its top.
      setAttrIfChanged(lbl, "text-anchor", "start");
      setAttrIfChanged(lbl, "x", bounds.x + 6);
      setAttrIfChanged(lbl, "y", bounds.y - 6);
    }
  }
}

// A closed group: one box where its contents would be — its name, the
// tokens in its own places, and what its moves are doing: the one running,
// else the pump's next, else one the workflow blocks.
function _updateClosedGroup(s, act, g, { vis, hit, lbl, toks, status }) {
  const { x, y } = state.view.boxes.get(g.id).layout;
  for (const rect of [vis, hit]) {
    setAttrIfChanged(rect, "x", x - MACRO_W / 2);
    setAttrIfChanged(rect, "y", y - MACRO_H / 2);
    setAttrIfChanged(rect, "width", MACRO_W);
    setAttrIfChanged(rect, "height", MACRO_H);
  }
  setAttrIfChanged(lbl, "text-anchor", "middle");
  setAttrIfChanged(lbl, "x", x);
  setAttrIfChanged(lbl, "y", y - MACRO_H / 2 + 16);

  const inside = [...state.view.owner].filter(([, gid]) => gid === g.id).map(([id]) => id);
  const tids = inside.filter(id => nodeOf(s.net, id)?.phases);
  const label = (tid) => nodeOf(s.net, tid).label;
  const running = tids.find(tid => act.runningSet.has(tid));
  const next = tids.find(tid => act.isNext(tid));
  const blocked = tids.find(tid => act.isBlocked(tid));
  vis.classList.toggle("has-enabled", tids.some(tid => act.isEnabled(tid)));
  vis.classList.toggle("running", !!running);
  vis.classList.toggle("next", !running && !!next);
  vis.classList.toggle("blocked", !running && !next && !!blocked);
  if (running) {
    const inst = act.runningByTr.get(running)[0];
    status.textContent = `▸ ${label(running)} ${instPhaseLabel(inst)}`;
  } else if (next) {
    status.textContent = `next: ${label(next)}`;
  } else if (blocked) {
    status.textContent = `blocked: ${label(blocked)}`;
  }
  setAttrIfChanged(status, "x", x);
  setAttrIfChanged(status, "y", y + MACRO_H / 2 - 10);

  // Tokens held inside: one row, as large as the row allows.
  const held = inside.filter(id => "capacity" in (nodeOf(s.net, id) || {}))
                     .flatMap(id => markingFor(s, id));
  const r = 10, stride = 2 * r + 4;
  held.slice(0, 5).forEach((tok, i, row) => {
    drawSingleToken(toks, tok, x + (i - (row.length - 1) / 2) * stride, y + 2, r);
  });
}

// --------------------------------------------------------------------------- //
// Macro transitions                                                           //
// --------------------------------------------------------------------------- //

const MACRO_W = 150;
const MACRO_H = 80;
const MACRO_BTN_W = 66;
const MACRO_BTN_H = 22;
const MACRO_BTN_GAP = 8;

function _buildMacroTransitions(s) {
  const macrosG = $("macros");
  macrosG._byId = new Map();
  for (const m of (s.net.macro_transitions || [])) {
    const g = el("g", {
      transform: `translate(${m.layout.x},${m.layout.y})`,
      "data-id": m.id, "data-kind": "macro",
    });
    g.classList.add("node");
    g.appendChild(el("rect", {
      class: "macro-bg",
      x: -MACRO_W / 2, y: -MACRO_H / 2, rx: 10, ry: 10,
      width: MACRO_W, height: MACRO_H,
    }));
    g.appendChild(el("rect", {
      class: "macro",
      x: -MACRO_W / 2, y: -MACRO_H / 2, rx: 10, ry: 10,
      width: MACRO_W, height: MACRO_H,
    }));
    g.appendChild(el("text", {
      class: "macro-label", x: 0, y: -MACRO_H / 2 + 14, text: m.label,
    }));

    // Full-width phase text + progress bar (between label and buttons)
    g.appendChild(el("text", {
      class: "macro-phase", x: 0, y: -4,
      "text-anchor": "middle", display: "none",
    }));
    const barPad = 6;
    const barW = MACRO_W - barPad * 2;
    g.appendChild(el("rect", {
      class: "macro-bar-bg",
      x: -barW / 2, y: 6, width: barW, height: 3, rx: 1.5,
      display: "none",
    }));
    g.appendChild(el("rect", {
      class: "macro-bar-fill",
      x: -barW / 2, y: 6, width: 0, height: 3, rx: 1.5,
      display: "none",
    }));

    // Child buttons — compact, bottom-aligned
    const n = m.children.length;
    const totalW = n * MACRO_BTN_W + (n - 1) * MACRO_BTN_GAP;
    const startX = -totalW / 2;
    const btnY = MACRO_H / 2 - MACRO_BTN_H - 6;
    const btns = g._btns = new Map();

    m.children.forEach((childId, i) => {
      const bx = startX + i * (MACRO_BTN_W + MACRO_BTN_GAP);

      const btnG = el("g", {
        "data-kind": "macro-child",
        "data-macro-id": m.id,
        "data-tid": childId,
        transform: `translate(${bx}, ${btnY})`,
      });
      btnG.classList.add("node");
      btnG.appendChild(el("rect", {
        class: "macro-btn",
        width: MACRO_BTN_W, height: MACRO_BTN_H, rx: 4, ry: 4,
      }));
      btnG.appendChild(el("text", {
        class: "macro-btn-label",
        x: MACRO_BTN_W / 2, y: MACRO_BTN_H / 2 + 4,
        "text-anchor": "middle",
      }));
      btns.set(childId, btnG);
      g.appendChild(btnG);
    });

    macrosG._byId.set(m.id, g);
    macrosG.appendChild(g);
  }
}

function _updateMacroTransitions(s, act) {
  const macrosG = $("macros");

  for (const m of (s.net.macro_transitions || [])) {
    const g = macrosG._byId.get(m.id);
    if (!g) continue;
    showNode(g, !state.view.owner.has(m.id));

    setAttrIfChanged(g, "transform", `translate(${m.layout.x},${m.layout.y})`);

    // Macro box highlights when any child is enabled
    const hasAnyEnabled = m.children.some(cid => act.isEnabled(cid));
    const macroRects = g.querySelectorAll("rect.macro, rect.macro-bg");
    macroRects.forEach(r => r.classList.toggle("has-enabled", hasAnyEnabled));

    for (const childId of m.children) {
      const btnG = g._btns.get(childId);
      if (!btnG) continue;

      const enabled = act.isEnabled(childId);
      const insts = act.runningByTr.get(childId) || [];
      const inst = insts[0];
      const failed = act.failedSet.has(childId);

      const cls = ["macro-btn"];
      if (enabled)        cls.push("enabled");
      if (act.isBlocked(childId)) cls.push("blocked");
      if (act.isNext(childId)) cls.push("next");
      if (inst)           cls.push("running");
      if (failed)         cls.push("failed");

      const rect = btnG.querySelector("rect");
      rect.setAttribute("class", cls.join(" "));

      const lbl = btnG.querySelector("text.macro-btn-label");
      const child = nodeOf(s.net, childId);
      lbl.textContent = child ? child.label : childId;
    }

    // Full-width phase text + progress bar (show first running child's info)
    const phaseEl = g.querySelector("text.macro-phase");
    const barBg  = g.querySelector("rect.macro-bar-bg");
    const barFg  = g.querySelector("rect.macro-bar-fill");
    const runningChild = m.children.map(cid => ({cid, inst: (act.runningByTr.get(cid) || [])[0]})).find(x => x.inst);
    if (runningChild) {
      const { inst } = runningChild;
      const isManual = instManual(inst);
      phaseEl.textContent = `▸ ${inst.phase_name}`
        + (isManual ? " (manual)" : ` ${instPhaseLabel(inst)}`);
      phaseEl.removeAttribute("display");
      barBg.removeAttribute("display");
      const frac = instFrac(inst);
      const barW = MACRO_W - 12;
      barFg.setAttribute("width", barW * frac);
      barFg.setAttribute("class", "macro-bar-fill" + (isManual ? " manual" : "") + (inst.phase_command ? " device" : ""));
      barFg.removeAttribute("display");
    } else {
      phaseEl.setAttribute("display", "none");
      barBg.setAttribute("display", "none");
      barFg.setAttribute("display", "none");
    }
  }
}

function computeGroupBounds(g, s, seen = new Set()) {
  const PAD = 16;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const cid of (g.children || [])) {
    if (seen.has(cid)) continue;
    seen.add(cid);
    // Check if the child is a sub-group.
    const sub = (s.net.groups || []).find(gr => gr.id === cid);
    if (sub) {
      const b = computeGroupBounds(sub, s, seen);
      minX = Math.min(minX, b.x);
      minY = Math.min(minY, b.y);
      maxX = Math.max(maxX, b.x + b.w);
      maxY = Math.max(maxY, b.y + b.h);
      continue;
    }
    const node = nodeOf(s.net, cid);
    if (!node) continue;
    const isTr = "phases" in node;
    const isMacro = "children" in node;
    const isPlace = "capacity" in node;
    const hw = isTr ? TR_W / 2 : isMacro ? MACRO_W / 2 : (isPlace || "inputs" in node ? PLACE_R : 0);
    const hh = isTr ? TR_H / 2 : isMacro ? MACRO_H / 2 : (isPlace || "inputs" in node ? PLACE_R : 0);
    minX = Math.min(minX, node.layout.x - hw);
    minY = Math.min(minY, node.layout.y - hh);
    maxX = Math.max(maxX, node.layout.x + hw);
    maxY = Math.max(maxY, node.layout.y + hh);
  }
  if (!isFinite(minX)) return { x: 0, y: 0, w: 0, h: 0 };
  return {
    x: minX - PAD,
    y: minY - PAD,
    w: (maxX - minX) + 2 * PAD,
    h: (maxY - minY) + 2 * PAD,
  };
}

function progressFraction(elapsed, duration) {
  if (!duration) return 0;
  return Math.max(0, Math.min(1, elapsed / duration));
}

// --- device-command phase helpers --------------------------------------
// A command-backed phase runs on the device, not the tick clock: it is not
// "manual" (no operator confirm) and its progress comes from the device.
function instManual(inst) {
  return inst.phase_manual && !inst.phase_command;
}
function instPhaseLabel(inst) {
  if (instManual(inst)) return "(manual)";
  if (inst.phase_command) return `${Math.round((inst.command_progress ?? 0) * 100)}%`;
  return `${inst.phase_elapsed}/${inst.phase_duration}`;
}
function instFrac(inst) {
  return inst.phase_command
    ? (inst.command_progress ?? 0)
    : progressFraction(inst.total_elapsed, inst.total_duration);
}

// --- drill-in: phase stepper + device command card ---------------------
function phaseStripHtml(t, inst) {
  const phases = inst ? inst.phases : (t.phases || []);
  if (!phases.length) return "";
  const total = phases.reduce((a, p) => a + Math.max(0, p.duration || 0), 0);
  const segs = phases.map((p, i) => {
    const w = total > 0
      ? (Math.max(0, p.duration || 0) / total) * 100
      : 100 / phases.length;
    const kind = p.manual ? "manual" : (p.command ? "device" : "normal");
    const active = inst && inst.phase_index === i;
    const hint = p.name + (p.manual ? " · manual"
                  : p.command ? (p.command.device ? ` · ${p.command.device}.${p.command.name}` : " · device")
                  : "");
    return `<div class="phase-seg ${kind}${active ? " active" : ""}"`
      + ` style="width:${w}%" title="${escapeHTML(hint)}">${escapeHTML(p.name)}</div>`;
  }).join("");
  const state = inst
    ? `<div class="phase-state">▸ ${instPhaseLabel(inst)}</div>`
    : `<div class="phase-state muted">${moveDuration(t)}</div>`;
  return `<div class="phase-strip">${segs}</div>${state}`;
}

function deviceCardHtml(s, inst) {
  const ph = inst.phases && inst.phases[inst.phase_index];
  const cmd = ph && ph.command;
  if (!cmd) return "";
  const dev = (s.devices || []).find(d => d.id === cmd.device);
  const pct = Math.round((inst.command_progress ?? 0) * 100);
  const bound = dev
    ? (dev.bound
        ? { text: "bound", title: `Bound to the cell's ${dev.id} — when the plan says ${dev.id}, this is the device.` }
        : { text: "unbound", title: "Not bound — the cell's plan doesn't talk about this device." })
    : { text: "not provisioned", title: "The plan names a device that isn't here." };
  return `<div class="device-card">`
    + `<div class="device-head">`
    + `<span class="tag">${escapeHTML(cmd.device)}</span>`
    + `<span class="cmd">${escapeHTML(cmd.name)}</span>`
    + `<span class="provider">${dev ? escapeHTML(dev.provider) : "device"}</span>`
    + `</div>`
    + (Object.keys(cmd.args || {}).length
        ? `<pre class="device-args">${escapeHTML(JSON.stringify(cmd.args))}</pre>` : "")
    + `<div class="progress"><div class="bar" style="width:${pct}%"></div></div>`
    + `<div class="device-status">${inst.state} · ${pct}% · <span title="${escapeHTML(bound.title)}">${escapeHTML(bound.text)}</span></div>`
    + (inst.error ? `<div class="device-error">${escapeHTML(inst.error)}</div>` : "")
    + `</div>`;
}

// A disc split into one wedge per token — or a whole disc for one.
function drawPie(g, toks, tx, ty, r, tip) {
  if (toks.length === 1) {
    const c = el("circle", { class: "token", cx: tx, cy: ty, r,
                             style: `fill:${state.palette.colourOf(toks[0])}` });
    c.appendChild(el("title", { text: tip }));
    g.appendChild(c);
    return;
  }
  toks.forEach((p, i) => {
    const a0 = (i / toks.length) * Math.PI * 2 - Math.PI / 2;
    const a1 = ((i + 1) / toks.length) * Math.PI * 2 - Math.PI / 2;
    const x0 = tx + Math.cos(a0) * r, y0 = ty + Math.sin(a0) * r;
    const x1 = tx + Math.cos(a1) * r, y1 = ty + Math.sin(a1) * r;
    const large = (a1 - a0) > Math.PI ? 1 : 0;
    const d = `M${tx},${ty} L${x0},${y0} A${r},${r} 0 ${large} 1 ${x1},${y1} Z`;
    const path = el("path", { d, class: "token composite",
                              style: `fill:${state.palette.colourOf(p)}` });
    path.appendChild(el("title", { text: tip }));
    g.appendChild(path);
  });
  g.appendChild(el("circle", { cx: tx, cy: ty, r: r + 0.5,
                               fill: "none", stroke: "#000", "stroke-width": 1 }));
}

// Rings mode: each resource a ring in its colour, outermost first; what they
// hold fills the centre — hollow when they hold nothing, so an empty vise or
// a free gripper reads at a glance. Returns the centre's fill, for the label.
function drawRinged(g, tok, tx, ty, r, tip) {
  const { rings, contents } = containment(tok);
  // Ring width grows with the token, but every ring leaves a centre.
  const w = rings.length ? Math.min(r * 0.22, (r - 3) / rings.length) : 0;
  const core = r - w * rings.length;
  if (contents.length) drawPie(g, contents, tx, ty, core, tip);
  else {
    const c = el("circle", { class: "token hollow", cx: tx, cy: ty, r: core });
    c.appendChild(el("title", { text: tip }));
    g.appendChild(c);
  }
  rings.forEach((res, i) => {
    const c = el("circle", { class: "token ring", cx: tx, cy: ty, r: r - w * i - w / 2,
                             style: `stroke:${state.palette.colourOf(res)};stroke-width:${w}` });
    c.appendChild(el("title", { text: tip }));
    g.appendChild(c);
  });
  return contents.length ? state.palette.colourOf(contents[0]) : null;
}

function drawSingleToken(g, tok, tx, ty, r, ageScale = 0) {
  const parts = tok.parts ? Object.values(tok.parts) : null;
  const tip = tokenTooltip(tok);
  let under;                       // the fill the label sits on; null = none
  if (state.rings) {
    under = drawRinged(g, tok, tx, ty, r, tip);
  } else {
    // Pie mode: a composite is one wedge per part (a 1-part composite ≈ its part).
    const toks = parts && parts.length ? parts : [tok];
    drawPie(g, toks, tx, ty, r, tip);
    under = state.palette.colourOf(toks[0]);
  }
  // Age ring: outer arc that fills clockwise from 12 o'clock as the
  // token's age approaches the max min_age guard targeting its place.
  if (ageScale > 0 && typeof tok.age === "number") {
    const age = Math.max(0, tok.age);
    const frac = Math.min(1, age / ageScale);
    if (frac > 0) {
      const ringR = r + 2.2;
      const ready = frac >= 1;
      if (ready) {
        g.appendChild(el("circle", {
          cx: tx, cy: ty, r: ringR, class: "age-ring ready",
          fill: "none",
        }));
      } else {
        const a0 = -Math.PI / 2;
        const a1 = a0 + frac * Math.PI * 2;
        const x0 = tx + Math.cos(a0) * ringR, y0 = ty + Math.sin(a0) * ringR;
        const x1 = tx + Math.cos(a1) * ringR, y1 = ty + Math.sin(a1) * ringR;
        const large = frac > 0.5 ? 1 : 0;
        g.appendChild(el("path", {
          d: `M${x0},${y0} A${ringR},${ringR} 0 ${large} 1 ${x1},${y1}`,
          class: "age-ring", fill: "none",
        }));
      }
    }
  }
  // Rings: the centre names what fills it; the rings' colours say what holds it.
  const label = shortName(state.rings ? centre(tok) : tok);
  const size = Math.max(8, r * 0.62);          // grows with the token
  if (label) g.appendChild(el("text", {
    class: "token-label", x: tx, y: ty + size * 0.36, text: label,
    style: `fill:${under ? inkOn(under) : "var(--text)"};font-size:${size}px`,
  }));
}

function tokenTooltip(tok) {
  const state = tok.data && tok.data.state ? ` · state:${tok.data.state}` : "";
  const head = `${tok.kind || "token"} · ${tok.resource_id || tok.data?.label || tok.id}${state}`;
  if (!tok.parts) return head;
  const sub = Object.entries(tok.parts)
    .map(([role, p]) => {
      const ps = p.data && p.data.state ? ` (${p.kind}, ${p.data.state})` : ` (${p.kind})`;
      return `  ${role}: ${p.resource_id || p.data?.label || p.id}${ps}`;
    });
  return `${head}\n${sub.join("\n")}`;
}

// Synthesize the composite shape currently held by one running instance.
// The engine doesn't materialise the (possibly imaginary) composite that
// lives "inside" a transition — that only happens on completion via
// Pack/Ref expressions. For visualisation we build a transient composite
// whose parts are the leaf tokens the firing is holding right now: each
// consumed top-level token is unpacked into its own parts (if any) so
// the resulting bubble shows one slice per real subject (e.g. part,
// robot, cnc) rather than a top-level + duplicates.
function synthComposite(consumed, id) {
  const parts = {};
  let i = 0;
  for (const tok of (consumed || [])) {
    const sub = tok.parts && Object.keys(tok.parts).length ? tok.parts : { [`_${i++}`]: tok };
    for (const [role, p] of Object.entries(sub)) parts[role] = p;
  }
  return { id, kind: "held", data: {}, parts };
}

function synthHeldComposite(inst) {
  return synthComposite(inst.consumed, `held:${inst.id}`);
}

function arcEndpoints(src, dst) {
  const x1 = src.layout.x, y1 = src.layout.y;
  const x2 = dst.layout.x, y2 = dst.layout.y;
  const dx = x2 - x1, dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len, uy = dy / len;
  const isTr = (n) => "phases" in n;
  const isMacro = (n) => "children" in n;
  const isPlace = (n) => "capacity" in n;
  const offSrc = isTr(src) ? clipRect(ux, uy, TR_W, TR_H)
    : isMacro(src) ? clipRect(ux, uy, MACRO_W, MACRO_H)
    : (isPlace(src) ? PLACE_R : MERGE_R) + 1;
  const offDst = isTr(dst) ? clipRect(ux, uy, TR_W, TR_H)
    : isMacro(dst) ? clipRect(ux, uy, MACRO_W, MACRO_H)
    : (isPlace(dst) ? PLACE_R : MERGE_R) + 1;
  return [x1 + ux * offSrc, y1 + uy * offSrc, x2 - ux * offDst, y2 - uy * offDst];
}

function clipRect(ux, uy, w, h) {
  const tx = Math.abs(ux) < 1e-6 ? Infinity : (w / 2) / Math.abs(ux);
  const ty = Math.abs(uy) < 1e-6 ? Infinity : (h / 2) / Math.abs(uy);
  return Math.min(tx, ty);
}

// --------------------------------------------------------------------------- //
// Sidebar                                                                     //
// --------------------------------------------------------------------------- //

function renderSidebar(s) {
  renderCell(s);
  renderLegend(s);
  renderWorld(s);
  renderDevices(s);
  renderResources(s);
  renderNextLine(s);
  renderTransitionList(s);
  renderSafety(s);
  updateRunProgress(s);
  renderEvents(s);
  renderDetails(s);
}

// --------------------------------------------------------------------------- //
// Enabled / Running side panels                                               //
// --------------------------------------------------------------------------- //

// Stable-order transition list — each transition gets one row that
// never moves.  New transitions appear at the top; existing rows stay
// in place and just change appearance (enabled ↔ running) until they
// leave the system.

function renderTransitionList(s) {
  const ul = $("transitionList");
  const insts = (s.instances || []).filter(i => i.state === "running");
  const en = (s.enabled || []);

  // Build active set and group instances by transition_id.
  const activeTids = new Set();
  for (const inst of insts) activeTids.add(inst.transition_id);
  for (const e of en) activeTids.add(e.transition_id);
  const total = activeTids.size;
  $("transitionCount").textContent = total ? `(${total})` : "";

  if (!total) {
    ul.innerHTML = "";
    state.transient.transitionOrder.length = 0;
    const li = document.createElement("li");
    li.className = "muted small"; li.textContent = "(none)";
    ul.appendChild(li);
    return;
  }

  // Maintain stable insertion order — new transitions prepended.
  for (const tid of activeTids) {
    if (!state.transient.transitionOrder.includes(tid)) state.transient.transitionOrder.unshift(tid);
  }
  for (let i = state.transient.transitionOrder.length - 1; i >= 0; i--) {
    if (!activeTids.has(state.transient.transitionOrder[i])) state.transient.transitionOrder.splice(i, 1);
  }

  const enMap = new Map(en.map(e => [e.transition_id, e]));
  const instGroups = new Map();
  for (const inst of insts) {
    if (!instGroups.has(inst.transition_id)) instGroups.set(inst.transition_id, []);
    instGroups.get(inst.transition_id).push(inst);
  }

  // Build items: one primary entry per transition (key t:{tid}), plus
  // extra entries for overlapping instances (key i:{instance_id}).
  const items = [];
  for (const tid of state.transient.transitionOrder) {
    const group = instGroups.get(tid);
    if (group) {
      items.push({ kind: "inst", inst: group[0], key: `t:${tid}`, tid });
      for (let i = 1; i < group.length; i++) {
        items.push({ kind: "inst", inst: group[i], key: `i:${group[i].id}`, tid: null });
      }
    } else if (enMap.has(tid)) {
      items.push({ kind: "en", en: enMap.get(tid), key: `t:${tid}`, tid });
    }
  }

  // One skeleton per row kind; create and kind-change share it, and the
  // per-snapshot update fills the blanks.
  function buildRow(li, item) {
    li.dataset.itemKind = item.kind;
    if (item.kind === "inst") {
      li.className = "running";
      li.innerHTML =
        `<div><span class="label"></span> <span class="meta"></span></div>` +
        `<div class="actions"><button class="btn small" data-action="complete" data-iid="${item.inst.id}"></button></div>` +
        `<div class="progress"><div class="bar"></div></div>`;
    } else {
      li.className = "enabled";
      li.innerHTML =
        `<div><span class="label"></span> <span class="meta"></span></div>` +
        `<div class="actions"><button class="btn small primary" data-action="fire" data-tid="${item.tid}" title="Start this move now">Start ▸</button></div>`;
    }
  }

  function updateRow(li, item) {
    if (item.kind === "inst") updateRunningItem(li, item.inst, s);
    else updateEnabledItem(li, item.en, s);
  }

  renderKeyedList(ul, items,
    item => item.key,
    (li, item) => { buildRow(li, item); updateRow(li, item); },
    (li, item) => {
      if (li.dataset.itemKind !== item.kind) buildRow(li, item);
      updateRow(li, item);
    },
  );
}

// "Next step: …" — the move the pump's next step fires and, in the same
// breath, the mechanism that decided it (s.next.why).
function renderNextLine(s) {
  const line = $("nextLine");
  if (!line) return;   // a page cached from before the line existed
  const n = s.next;
  line.classList.toggle("hidden", !n);
  if (!n) return;
  const label = (tid) => escapeHTML(nodeOf(s.net, tid)?.label || tid);
  const what = n.transition ? `<b>${label(n.transition)}</b>`
    : n.among.length ? `one of ${n.among.map(t => `<b>${label(t)}</b>`).join(", ")}`
    : "nothing";
  line.innerHTML = `Next step: ${what} <span class="muted">— ${escapeHTML(n.why)}</span>`;
}

function updateEnabledItem(li, e, s) {
  const t = s.net.transitions.find(t => t.id === e.transition_id);
  const bindings = e.bindings || [];
  const why = (s.blocked || {})[e.transition_id];
  li.querySelector(".label").textContent = t?.label || e.transition_id;
  const isNext = s.next && s.next.transition === e.transition_id;
  li.querySelector(".meta").textContent = why
    ? `blocked · ${blockedWords(s, why)}`
    : [isNext ? "next" : "", waysWords(bindings)].filter(Boolean).join(" · ");
  // The physics allows it; the workflow does not. Shown, never fired — and
  // marked so _updateButtonStates keeps the button disabled.
  li.className = why ? "blocked" : "enabled" + (isNext ? " next" : "");
  const btn = li.querySelector("button");
  if (why) btn.dataset.blocked = "1"; else delete btn.dataset.blocked;
  btn.disabled = !!why || !canAct();
}

function updateRunningItem(li, inst, s) {
  const t = s.net.transitions.find(t => t.id === inst.transition_id);
  const isManual = instManual(inst);
  const pct = Math.round(instFrac(inst) * 100);
  const phaseText = isManual
    ? `${escapeHTML(inst.phase_name)} manual`
    : inst.phase_command
      ? `${escapeHTML(inst.phase_name)} ${pct}%`
      : `${escapeHTML(inst.phase_name)} ${inst.phase_elapsed}/${inst.phase_duration}`;
  const totalText = `${inst.total_elapsed}/${inst.total_duration}`;
  li.querySelector(".label").textContent = t?.label || inst.transition_id;
  const btn = li.querySelector("button");
  if (inst.state === "failed") {
    // Holds its consumed tokens until the operator says the cell is as it
    // was. The verdict is the operator's; the row only offers it.
    li.className = "failed";
    li.querySelector(".meta").textContent = `failed at ${inst.phase_name} · ${inst.error || ""}`;
    btn.textContent = "Return tokens";
    btn.dataset.action = "return";
    delete btn.dataset.deviceOwned;
    btn.disabled = !canAct();
    btn.className = "btn small";
    li.querySelector(".bar").style.width = "0%";
    return;
  }
  btn.dataset.action = "complete";
  li.className = "running" + (isManual ? " manual" : "");
  li.querySelector(".meta").textContent = inst.phase_count > 1
    ? `${totalText} ticks · step ${inst.phase_index + 1} of ${inst.phase_count}: ${phaseText}`
    : isManual || inst.phase_command ? phaseText : `${totalText} ticks`;
  if (inst.phase_command) {
    // The device owns this phase's completion; the row's button is a
    // status, not a control. Marked so _updateButtonStates keeps it
    // disabled when it re-enables everything on connection state.
    btn.textContent = "device ▸";
    btn.dataset.deviceOwned = "1";
    btn.disabled = true;
    btn.className = "btn small";
  } else {
    btn.textContent = isManual ? "Confirm ✓" : "Advance ▸";
    delete btn.dataset.deviceOwned;
    btn.disabled = !canAct();
    btn.className = "btn small" + (isManual ? " primary" : "");
  }
  li.querySelector(".bar").style.width = `${pct}%`;
}

// The workflow report: what each rule removes, which moves it blocks.
// It depends only on the scenario and the workflow, so it is fetched once
// per pair; "show" draws that entry's example state on the canvas. With no
// workflow active the panel names the ones written for this net and how to
// start one — hidden only when there are none.
function renderSafety(s) {
  const panel = $("safetyPanel");
  if (!panel) return;   // a page cached from before the panel existed
  const key = `${s.scenario}|${s.workflow || ""}`;
  if (state.safety?.key === key) return;
  state.safety = { key, summary: null };
  $("safetyName").textContent = s.workflow || "";
  $("safetyBody").innerHTML = `<span class="muted">loading…</span>`;
  const fresh = () => state.safety?.key === key;   // not superseded while in flight
  if (!s.workflow) {
    api.workflows(s.scenario).then(r => {
      if (!fresh()) return;
      panel.classList.toggle("hidden", !r.workflows.length);
      $("safetyBody").innerHTML = workflowsHintHtml(s.scenario, r.workflows);
    });
    return;
  }
  panel.classList.remove("hidden");
  api.safety().then(summary => {
    if (!fresh()) return;
    state.safety.summary = summary;
    $("safetyBody").innerHTML = summary ? safetyHtml(summary, s) : `<span class="muted">no report</span>`;
    updateRunProgress(s);
  });
}

// This run, move by move — exactly what Step and Play will do: the lead-in,
// the loop that repeats (shown once, with how often), the lead-out. Where
// the live cell stands on it is updateRunProgress's, each render.
function batchHtml(b, row, name) {
  const title = (sec) => sec.name === "loop"
    ? `loop · ${sec.ticks} ticks × ${sec.repeats}` : `${sec.name} · ${sec.ticks} ticks`;
  return `<h4>This run — ${b.parts} part${b.parts === 1 ? "" : "s"}, ${b.ticks} ticks</h4>`
    + `<div id="runStatus" class="run-status small"></div>`
    + b.sections.map((sec, si) =>
        `<div class="batch-section">${escapeHTML(title(sec))}</div><ul class="safety-list">`
        + sec.steps.map((x, i) =>
            row("batch", `${si}:${i}`, `+${x.tick} ${x.move ? name(x.move) : "<b>part delivered</b>"}`,
                x.move ? `${x.takes} tick${x.takes === 1 ? "" : "s"}` : "", x.example)).join("")
        + `</ul>`).join("");
}

// The schedule's rows marked against the live cell: done, now, and the one
// drawn on the canvas; and a line saying whether the cell is on schedule.
function updateRunProgress(s) {
  const status = $("runStatus");
  const b = state.safety?.summary?.batch;
  if (!status || !b || !state.live) return;
  const steps = b.sections.flatMap((sec, si) => sec.steps.map((x, i) => ({ ...x, key: `${si}:${i}` })));
  const moves = steps.filter(x => x.move);
  const fired = state.transient.accumulatedEvents
    .filter(e => e.type === "transition_fired")
    .map(e => ({ move: e.payload.transition_id, tick: e.t }));
  const f = followSchedule(moves, fired, state.live.tick);
  const label = labelIn(s);
  const nowAt = f.state === "on" ? steps.indexOf(moves[f.done])
    : f.state === "finished" ? steps.length : steps.indexOf(moves[f.done]);
  for (const btn of $("safetyBody").querySelectorAll('[data-show="batch"]')) {
    const at = steps.findIndex(x => x.key === btn.dataset.index);
    const li = btn.closest("li");
    li.classList.toggle("done", at < nowAt);
    li.classList.toggle("now", f.state === "on" && at === nowAt);
    li.classList.toggle("shown", state.example?.key === `batch:${btn.dataset.index}`);
  }
  status.className = `run-status small ${f.state}${f.late ? " late" : ""}`;
  status.textContent = f.state === "finished" ? "The live cell has done every move of this run."
    : f.state === "on"
      ? `The live cell is on this schedule: ${f.done} of ${moves.length} moves done`
        + (f.late ? `, ${f.late} tick${f.late === 1 ? "" : "s"} behind — time passed without the next move.` : ".")
      : `The live cell left this schedule at move ${f.done + 1}: it did ${label(f.got.move)} at tick ${f.got.tick}`
        + (f.want ? `, where this list has ${label(f.want.move)} at +${f.want.tick}.` : ".")
        + " The plan still picks each move from where the cell stands; Reset to follow this list from the start.";
}

function workflowsHintHtml(scenario, names) {
  const items = names.map(n =>
    `<li><code>--workflow ${escapeHTML(n)}</code></li>`).join("");
  return `<div class="muted small">None active. Written for <b>${escapeHTML(scenario)}</b> —`
    + ` restart the server with one to hold back unsafe moves and see its report:</div>`
    + `<ul class="safety-list">${items}</ul>`;
}

// Transitions are named by their labels, as on the canvas; the id — what
// the YAML and the text report use — shows on hover.
function safetyHtml(r, s) {
  const name = (tid) => {
    const t = nodeOf(s.net, tid);
    return `<b title="${escapeHTML(tid)}">${escapeHTML(t?.label || tid)}</b>`;
  };
  const words = (p) => escapeHTML(predicateWords(p, labelIn(s)));
  const count = (n) => Number(n).toLocaleString("en");
  const row = (kind, i, text, n, example) =>
    `<li><span class="text">${text}</span> <span class="muted">${n}</span>`
    + (example ? ` <button class="btn small ghost" data-show="${kind}" data-index="${i}">show</button>` : "")
    + `</li>`;
  const checks = (r.impossible || []).map(rule =>
    row("impossible", 0, `✓ never happens: ${words(rule)}`, `checked in all ${count(r.states)} states`, null));
  const rules = checks.concat(r.rules.map((x, i) =>
    row("rules", i, `never: ${words(x.rule)}`, `rules out ${count(x.removes)} states`, x.example))
    .concat((r.bans || []).map((x, i) =>
      row("bans", i, (x.kind === "allow" ? `start ${name(x.transition)} only while`
                                          : `never start ${name(x.transition)} while`)
                     + ` ${words(x.when)}`,
          `blocks it in ${count(x.states)} states`, x.example))));
  const blocked = r.blocked.map((x, i) =>
    row("blocked", i, `${name(x.transition)} ${escapeHTML(blockedWords(s, x.reason))}`,
        `in ${count(x.states)} states`, x.example));
  const hasRules = r.rules.length || (r.bans || []).length;
  // The steady rhythm is a reference number; the moves shown are the run's.
  const summary = [
    `Checked ${count(r.states)} states of the cell.`,
    `In ${count(r.doomed_by_physics)} the cell would jam whatever it did; the plan keeps out of them.`,
    hasRules ? (r.stranded ? `The rules make ${count(r.stranded)} more states jam.`
                           : "The rules add no jams.") : "",
    r.prefer ? `The plan goes for ${escapeHTML(r.prefer.replace("_", " "))}.` : "",
    r.rhythm ? `Steady rate: ${(r.rhythm.ticks / r.rhythm.parts).toFixed(1)} ticks a part.` : "",
  ].filter(Boolean).join(" ");
  return `<div class="muted small">${summary}</div>`
    + (r.start_can_produce ? "" : `<div class="device-error">The start cannot keep producing under these rules.</div>`)
    + (rules.length ? `<h4>Rules</h4><ul class="safety-list">${rules.join("")}</ul>` : "")
    + (blocked.length ? `<h4>Blocked moves</h4><ul class="safety-list">${blocked.join("")}</ul>` : "")
    + (r.batch ? batchHtml(r.batch, row, name) : "");
}

// What the drawing's marks mean: moves' outlines, arcs, and this net's
// colours — its part states in order and its resource types. Set once per
// scenario; the colours come from the live palette, as the tokens' do.
function renderLegend(s) {
  const body = $("legendBody");
  if (body.dataset.scenario === s.scenario) return;
  body.dataset.scenario = s.scenario;
  const box = (stroke, extra = "") =>
    `<svg width="22" height="12"><rect x="1" y="1" width="20" height="10" rx="3" fill="var(--bg-card)" `
    + `stroke="${stroke}" stroke-width="2" ${extra}/></svg>`;
  const line = (dash, end) =>
    `<svg width="26" height="12"><line x1="1" y1="6" x2="${end === "o" ? 19 : 21}" y2="6" stroke="var(--muted)" `
    + `stroke-width="1.5" ${dash ? `stroke-dasharray="1.5 3" stroke-linecap="round"` : ""}/>`
    + (end === "o" ? `<circle cx="22" cy="6" r="3" fill="var(--bg)" stroke="var(--muted)" stroke-width="1.5"/>`
                   : `<path d="M20,2 L26,6 L20,10 Z" fill="var(--muted)"/>`) + `</svg>`;
  const dot = (fill) => `<svg width="12" height="12"><circle cx="6" cy="6" r="5" fill="${fill}"/></svg>`;
  const item = (mark, text) => `<span class="legend-item">${mark}${escapeHTML(text)}</span>`;
  const row = (title, items) => items.length
    ? `<div class="legend-row"><span class="muted">${title}</span>${items.join("")}</div>` : "";
  const { stateColour, typeColour } = state.palette;
  // A by-product is a token of another kind that holds nothing: in a place
  // now, or made by an output that packs nothing (op1's offcut).
  const byProduct = (kind) => kind && !PART_KINDS.includes(kind);
  const hasByProduct = s.net.places.some(p => (p.tokens || []).some(t =>
    byProduct(t.kind) && !t.resource_type && !Object.keys(t.parts || {}).length))
    || s.net.transitions.some(t => (t.produce || []).some(a =>
      a.expr?.pack && !Object.keys(a.expr.pack).length && byProduct(a.expr.kind)));
  body.innerHTML =
    row("moves", [
      item(box("var(--ok)"), "can start"),
      item(box("var(--accent)", `stroke-width="3"`), "next"),
      item(box("var(--accent)", `stroke-dasharray="3 3"`), "one of the next"),
      item(box("var(--warn)", `stroke-dasharray="4 3"`), "blocked"),
      item(box("var(--info)"), "running"),
    ])
    + row("arcs", [item(line(false), "takes / gives"), item(line(true), "needs"),
                   item(line(true, "o"), "needs empty")])
    + row("parts", [...stateColour].map(([st, c]) => item(dot(c), st))
                     .concat(hasByProduct ? [item(dot(BY_PRODUCT), "by-product")] : []))
    + row("resources", [...typeColour].map(([type, c]) => item(dot(c), type)));
}

// What this cell is: the scenario's description, its first paragraph
// shown and the rest a click away. Set once per scenario.
function renderCell(s) {
  const panel = $("cellPanel");
  if (panel.dataset.scenario === s.scenario) return;
  panel.dataset.scenario = s.scenario;
  const [first, ...rest] = (s.net.description || "").trim().split(/\n\s*\n/);
  panel.classList.toggle("hidden", !first);
  $("cellName").textContent = s.net.name || s.scenario;
  $("cellSummary").textContent = (first || "").replace(/\s+/g, " ");
  $("cellMore").innerHTML = rest.map(p => `<p>${escapeHTML(p.replace(/\s+/g, " "))}</p>`).join("");
  $("cellAbout").classList.toggle("single", !rest.length);
}

function renderWorld(s) {
  const panel = $("worldPanel");
  const body  = $("worldBody");
  if (!panel || !body) return;
  const w = s && s.world;
  if (!w) { panel.classList.add("hidden"); return; }
  panel.classList.remove("hidden");

  const g1 = w.gripper1 ? `<span class="tag grip">G1:${w.gripper1}</span>` : "";
  const g2 = w.gripper2 ? `<span class="tag grip">G2:${w.gripper2}</span>` : "";
  const grip = g1 || g2 ? `${g1} ${g2}` : `<span class="tag grip">empty</span>`;

  function viseTag(v) {
    if (!v) return `<span class="tag vise-empty">−</span>`;
    const cls = v.part ? `vise-${v.part.toLowerCase()}` : "vise-empty";
    const txt = v.part ? `${v.id}:${v.part}` : `${v.id}`;
    return `<span class="tag ${cls}">${escapeHTML(txt)}</span>`;
  }

  body.innerHTML = `
    <div class="world-row"><span class="label">arm</span><span class="tag arm">${escapeHTML(w.arm_position)}</span></div>
    <div class="world-row"><span class="label">grip</span><span class="value">${grip}</span></div>
    <div class="world-row"><span class="label">parts</span>
      <span class="tag src">src ${w.source_count}</span>
      <span class="tag out">out ${w.output_count}</span>
    </div>
    <div class="world-row"><span class="label">vises</span>
      <div class="world-vises">
        ${viseTag(w.station_vise)}
        ${viseTag(w.cnc_bay1)}
        ${viseTag(w.cnc_bay2)}
      </div>
    </div>
  `;
}

// --- tool centre point indicator ---------------------------------------
// The TCP is standing state, not activity: it outlives the move that set it,
// so it is read from the device's last accepted command rather than from a
// running instance. Any device whose last command carries a `tcp` arg gets
// the chip — nothing here knows the arm specifically.
//
// The "changed" highlight is held for a fixed window rather than being a CSS
// animation, because renderDevices rebuilds its nodes on every snapshot and
// an animation would restart with each one.
const TCP_FLASH_MS = 900;
let _tcpFlashTimer = null;

function tcpChipHtml(dev, now) {
  const args = dev.last_command && dev.last_command.args;
  const tcp = args && typeof args.tcp === "string" ? args.tcp : "";
  if (!tcp) {
    // Forget it, so the same TCP flashes again after a reset.
    state.transient.tcpSeen.delete(dev.id);
    return "";
  }
  const seen = state.transient.tcpSeen.get(dev.id);
  if (!seen || seen.tcp !== tcp) state.transient.tcpSeen.set(dev.id, { tcp, at: now });
  const fresh = now - state.transient.tcpSeen.get(dev.id).at < TCP_FLASH_MS;
  return `<span class="tcp${fresh ? " changed" : ""}" title="tool centre point">`
    + `<i>tcp</i>${escapeHTML(tcp)}</span>`;
}

// --- command completion --------------------------------------------------
// 100% is the one value a live command never holds: the device publishes it
// and finishes in the same breath, and the server advances the phase and
// dispatches the next command before anything can paint. The finish is real,
// so it is worth showing — hold the finished bar at 100% until the next
// command on that device actually reports progress, or the window runs out.
// Using only the dead time at the head of the next command means this can
// never mask live progress.
const CMD_DONE_MS = 400;
let _deviceRepaintTimer = null;

function activityHtml(dev, act, now) {
  const key = act ? act.key : null;
  const prev = state.transient.cmdSeen.get(dev.id);
  if (prev && prev.key !== key && !prev.err) {
    // A failure reports itself in the error line; only a success needs
    // holding, because only a success disappears silently.
    state.transient.cmdDone.set(dev.id, { at: now, cmd: prev.cmd });
  }
  if (act) state.transient.cmdSeen.set(dev.id, { key, cmd: act.cmd, err: act.error });
  else state.transient.cmdSeen.delete(dev.id);

  const done = state.transient.cmdDone.get(dev.id);
  if (done && now - done.at < CMD_DONE_MS && (!act || act.pct === 0)) {
    return `<div class="dev-activity done">`
      + `<span class="cmd">${escapeHTML(done.cmd)}</span>`
      + `<span class="pct">done</span>`
      + `<div class="progress"><div class="bar" style="width:100%"></div></div>`
      + `</div>`;
  }
  if (done) state.transient.cmdDone.delete(dev.id);

  if (!act) return `<div class="dev-activity muted">idle</div>`;
  return `<div class="dev-activity">`
    + `<span class="cmd">${escapeHTML(act.cmd)}</span>`
    + `<span class="muted pct">${act.pct}%</span>`
    + `<div class="progress"><div class="bar" style="width:${act.pct}%"></div></div>`
    + (act.error ? `<div class="device-error">${escapeHTML(act.error)}</div>` : "")
    + `</div>`;
}

function scheduleDeviceRepaint(now) {
  // Snapshots stop arriving when the pump is paused or a device falls idle,
  // so both held states need their own nudge to expire.
  let soonest = Infinity;
  const soon = (at, window) => {
    const left = window - (now - at);
    if (left > 0) soonest = Math.min(soonest, left);
  };
  for (const { at } of state.transient.tcpSeen.values()) soon(at, TCP_FLASH_MS);
  for (const { at } of state.transient.cmdDone.values()) soon(at, CMD_DONE_MS);
  clearTimeout(_deviceRepaintTimer);
  if (soonest === Infinity) return;
  _deviceRepaintTimer = setTimeout(() => {
    const s = viewState();
    if (s) renderDevices(s);
  }, soonest + 20);
}

function renderDevices(s) {
  const panel = $("devicePanel");
  const body  = $("deviceBody");
  const count = $("deviceCount");
  if (!panel || !body) return;
  const devs = (s && s.devices) || [];
  if (!devs.length) {
    panel.classList.add("hidden");
    body.innerHTML = "";
    return;
  }
  panel.classList.remove("hidden");
  if (count) count.textContent = devs.length;

  // Active command per device — read from the same instances the drill-in card
  // uses, so the two displays cannot disagree. `phase_command` is a bool flag;
  // the command itself lives in the instance's resolved phases.
  const busy = new Map(); // device_id -> {key, cmd, pct, error}
  for (const inst of (s.instances || [])) {
    if (!inst.phase_command || inst.state !== "running") continue;
    const ph = inst.phases && inst.phases[inst.phase_index];
    const cmd = ph && ph.command;
    if (!cmd) continue;
    busy.set(cmd.device, {
      // Identifies *this* command run: consecutive phases on one device are
      // separate commands even when they issue the same name.
      key: `${inst.id}#${inst.phase_index}`,
      cmd: cmd.name,
      pct: Math.round((inst.command_progress ?? 0) * 100),
      error: inst.error,
    });
  }

  const now = performance.now();
  body.innerHTML = devs.map(d => {
    const act = busy.get(d.id);
    const status = d.bound
      ? `<span class="dev-status bound" title="Bound to the cell's ${escapeHTML(d.id)} — when the plan says ${escapeHTML(d.id)}, this is the device.">● bound</span>`
      : `<span class="dev-status unbound" title="Not bound — the cell's plan doesn't talk about this device.">○ unbound</span>`;
    const caps = (d.commands || []).map(c =>
      `<span class="cap">${escapeHTML(c)}</span>`).join("");
    const activity = activityHtml(d, act, now);
    return `<div class="device-row">`
      + `<div class="device-head">`
      + `<span class="tag">${escapeHTML(d.id)}</span>`
      + tcpChipHtml(d, now)
      + `<span class="provider">${escapeHTML(d.provider)}</span>`
      + status
      + `</div>`
      + (caps ? `<div class="caps">${caps}</div>` : "")
      + activity
      + `</div>`;
  }).join("");
  scheduleDeviceRepaint(now);
}

function renderResources(s) {
  // Collect all resource tokens from places that declare a resource_pool.
  const list = $("resourceList"); list.innerHTML = "";
  const manualSet = new Set(s.manual_resources || []);
  const seen = new Map(); // resource_id -> {tok, location, busy}

  for (const p of s.net.places) {
    if (!p.resource_pool) continue;
    for (const tok of markingFor(s, p.id)) {
      if (!tok.resource_id) continue;
      seen.set(tok.resource_id, { tok, location: p.id, busy: false });
    }
  }
  // Anything else holding the same resource_id (via composite or in_*) is busy.
  for (const p of s.net.places) {
    for (const tok of markingFor(s, p.id)) {
      collectComposite(tok, (sub) => {
        if (!sub.resource_id) return;
        const e = seen.get(sub.resource_id);
        if (!e) seen.set(sub.resource_id, { tok: sub, location: p.id, busy: true });
        else if (p.resource_pool !== sub.resource_type) e.busy = true;
      });
    }
  }
  for (const inst of (s.instances || [])) {
    if (inst.state !== "running") continue;
    for (const v of Object.values(inst.binding || {})) {
      collectComposite(v, (sub) => {
        if (!sub.resource_id) return;
        const e = seen.get(sub.resource_id);
        if (e) e.busy = true;
        else seen.set(sub.resource_id, { tok: sub, location: inst.transition_id, busy: true });
      });
    }
  }

  const sorted = [...seen.values()].sort((a, b) =>
    a.tok.resource_id.localeCompare(b.tok.resource_id));
  if (sorted.length === 0) {
    const li = document.createElement("li");
    li.className = "muted small"; li.textContent = "(no named resources)";
    list.appendChild(li);
    return;
  }
  for (const { tok, busy } of sorted) {
    const li = document.createElement("li");
    li.className = "resource-chip"
      + (busy ? " busy" : "")
      + (manualSet.has(tok.resource_id) ? " manual" : "");
    li.title = `${tok.resource_type}: ${tok.resource_id}` + (busy ? " (busy)" : " (free)");
    li.innerHTML = `<span class="swatch" style="background:${state.palette.colourOf(tok)}"></span>`
      + `<span>${escapeHTML(tok.resource_id)}</span>`;
    li.addEventListener("click", () => selectNode("resource", tok.resource_id));
    list.appendChild(li);
  }
}

function collectComposite(tok, visit) {
  visit(tok);
  if (tok.parts) for (const p of Object.values(tok.parts)) collectComposite(p, visit);
}

function renderEvents(s) {
  $("eventCount").textContent = `(${s.event_count || 0})`;
  drawEvents(state.transient.accumulatedEvents);
}

function drawEvents(events) {
  const ev = $("eventList"); ev.innerHTML = "";
  const s = state.live;
  const label = s ? labelIn(s) : (id) => id;
  // Phase and failure events name only the instance; its fired event, the move.
  const moveOf = new Map(events.filter(e => e.type === "transition_fired")
    .map(e => [e.payload.instance_id, e.payload.transition_id]));
  // Show newest first; cap to 200.
  const slice = events.slice(-200);
  for (let i = slice.length - 1; i >= 0; i--) {
    const e = slice[i];
    const seq = e.seq;
    const li = document.createElement("li");
    const cls = (e.type || "").toLowerCase().replace(/[^a-z]/g, "-");
    li.className = cls;
    li.title = `event #${seq} — click to see the cell just after it`;
    if (state.scrubFrame === seq + 1) li.classList.add("scrubbed");
    li.innerHTML =
      `<span class="t">t ${escapeHTML(e.t)}</span>` +
      `<span>${escapeHTML(eventWords(e, label, (iid) => moveOf.get(iid)))}</span>`;
    li.addEventListener("click", () => scrubTo(seq + 1));
    ev.appendChild(li);
  }
}

function escapeHTML(s) {
  return String(s).replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderDetails(s) {
  const sel = state.selection;
  const body = $("detailsBody");
  const prevScroll = body.querySelector("pre")?.scrollTop ?? 0;
  const title = $("detailsTitle");
  if (!sel) {
    title.textContent = "Details";
    body.innerHTML = `<span class="muted">Click a place, a move or a resource.</span>`;
    return;
  }
  if (sel.kind === "place") {
    const p = s.net.places.find(p => p.id === sel.id);
    if (!p) return;
    const toks = markingFor(s, p.id);
    title.textContent = `Place — ${p.label}`;
    body.innerHTML =
      `<dl>` +
      `<dt>id</dt><dd>${escapeHTML(p.id)}</dd>` +
      `<dt>holds</dt><dd>${toks.length}${p.capacity != null ? ` of ${p.capacity}` : ""}</dd>` +
      (p.resource_pool ? `<dt>home of</dt><dd>the ${escapeHTML(p.resource_pool)}s</dd>` : "") +
      `</dl>` +
      (toks.length ? `<ul class="token-lines">${toks.map(t =>
        `<li>${escapeHTML(tokenTooltip(t))}</li>`).join("")}</ul>` : "") +
      `<details><summary class="muted small">raw data</summary>`
      + `<pre>${escapeHTML(JSON.stringify(toks, null, 2))}</pre></details>`;
  } else if (sel.kind === "merge") {
    const m = s.net.merges && s.net.merges.find(m => m.id === sel.id);
    if (!m) return;
    const toks = mergeMarkingFor(s, m.id);
    title.textContent = `Merge — ${m.label}`;
    body.innerHTML =
      `<dl>` +
      `<dt>id</dt><dd>${escapeHTML(m.id)}</dd>` +
      `<dt>inputs</dt><dd>${escapeHTML(m.inputs.join(", "))}</dd>` +
      `<dt>tokens</dt><dd>${toks.length}</dd>` +
      `</dl>` +
      `<pre>${escapeHTML(JSON.stringify(toks, null, 2))}</pre>`;
  } else if (sel.kind === "transition") {
    const t = s.net.transitions.find(t => t.id === sel.id);
    if (!t) return;
    const insts = (s.instances || []).filter(i => i.transition_id === t.id);
    const inst = insts.find(i => i.state === "running") || insts[0];
    title.textContent = `Move — ${t.label}`;
    body.innerHTML =
      `<dl>` +
      `<dt>id</dt><dd>${escapeHTML(t.id)}</dd>` +
      (inst ? `<dt>instance</dt><dd>${escapeHTML(inst.id)}</dd>` : "") +
      `</dl>` +
      moveStatusHtml(t, inst, s) +
      phaseStripHtml(t, inst) +
      (inst && inst.phase_command ? deviceCardHtml(s, inst) : "");
    const failed = inst && inst.state === "failed";
    if (failed && !inst.phase_command) {
      body.insertAdjacentHTML("beforeend", `<div class="device-error">${escapeHTML(inst.error || "failed")}</div>`);
    }
    if (inst && (failed || instManual(inst))) {
      const btn = document.createElement("button");
      btn.className = failed ? "btn small" : "btn small primary";
      btn.textContent = failed ? "Return tokens" : "Confirm phase ✓";
      btn.dataset.action = failed ? "return" : "complete"; btn.dataset.iid = inst.id;
      btn.disabled = !canAct();
      const wrap = document.createElement("div"); wrap.className = "actions";
      wrap.appendChild(btn);
      body.appendChild(wrap);
    }
  } else if (sel.kind === "resource") {
    title.textContent = `Resource — ${sel.id}`;
    const isManual = (s.manual_resources || []).includes(sel.id);
    body.innerHTML = `<dl><dt>manual gate</dt><dd>${isManual ? "ON" : "off"}</dd></dl>`;
    const btn = document.createElement("button");
    btn.className = "btn small";
    btn.textContent = isManual ? "Disable manual" : "Require manual confirm";
    btn.addEventListener("click", () => { if (canAct()) api.manual(sel.id, !isManual); });
    const wrap = document.createElement("div"); wrap.className = "actions";
    wrap.appendChild(btn);
    body.appendChild(wrap);
  }
  const pre = body.querySelector("pre");
  if (pre) pre.scrollTop = prevScroll;
}

// Where a move stands, in one line — and when it cannot start, what it
// waits for: each need, met (✓), not met (✗) or not known yet (?).
function moveStatusHtml(t, inst, s) {
  const why = (s.blocked || {})[t.id];
  const line = (cls, text) => `<div class="move-status ${cls}">${text}</div>`;
  if (inst?.state === "running") return line("running", "Running");
  if (why) return line("blocked", `Blocked by the workflow: ${escapeHTML(blockedWords(s, why))}`);
  if ((s.enabled || []).some(e => e.transition_id === t.id)) return line("enabled", "Can start now");
  const n = s.needs?.[t.id];
  if (!n) return "";
  const label = labelIn(s);
  const mark = (met) => met === true ? "✓" : met === false ? "✗" : "?";
  const cls = (met) => met === true ? "met" : met === false ? "unmet" : "unknown";
  const item = (text, met) => `<span class="need ${cls(met)}">${mark(met)} ${escapeHTML(text)}</span>`;
  const group = (title, items) => items.length
    ? `<div class="needs-group"><span class="muted">${title}</span> ${items.join(" ")}</div>` : "";
  const when = n.when.map((alt, i) => (i ? `<span class="muted">or</span> ` : "")
    + alt.map(x => item(termWords(x.term, label), x.met)).join(" "));
  const all = [...n.take, ...n.room, ...n.when.flat()];
  const together = all.every(x => x.met === true)
    ? `<div class="muted small">Each need is met on its own, but not all by the same part.</div>` : "";
  return line("waits", "Waits for")
    + `<div class="needs">`
    + group("takes from", n.take.map(x => item(label(x.place), x.met)))
    + group("only when", when)
    + group("room in", n.room.map(x => item(label(x.place), x.met)))
    + together + `</div>`;
}

// A node's name as the graph shows it; the id when there is no such node.
function labelIn(s) {
  return (id) => nodeOf(s.net, id)?.label || id;
}

function blockedWords(s, reason) {
  return reasonWords(reason, labelIn(s), labelIn(s));
}

// What a drawn example is, in a sentence for the banner over the graph.
function exampleTitle(kind, entry, s) {
  const label = labelIn(s);
  if (kind === "batch") return `This run at tick ${entry.tick}: `
    + (entry.move ? `${label(entry.move)} starts` : "a part is delivered");
  if (kind === "blocked") return `A state where ${label(entry.transition)} is blocked — it `
    + blockedWords(s, entry.reason);
  if (kind === "rules") return `A state the rule rules out: never ${predicateWords(entry.rule, label)}`;
  if (kind === "bans") return `A state where the rule blocks ${label(entry.transition)}`;
  return "An example state";
}

function selectNode(kind, id) {
  state.selection = { kind, id };
  render();
}

// --------------------------------------------------------------------------- //
// Header / scrubber                                                           //
// --------------------------------------------------------------------------- //

function renderMeta(s) {
  $("tick").textContent    = s.tick;
  $("evCount").textContent = s.event_count;
  const goal = $("goalLabel");
  const off = !!s.goal_override;
  // A net without a goal table has no goal to show or lift.
  $("goalWrap").hidden = !(s.net.goals || []).length;
  if (s.goal) {
    goal.textContent = `goal ${s.goal}` + (off ? " (off)" : "");
    goal.classList.add("active");
  } else {
    goal.textContent = off ? "goals off" : "goal —";
    goal.classList.remove("active");
  }
  goal.classList.toggle("override", off);
  goal.title = off
    ? "Goal gating off — click to restore"
    : "Active goal from the decision table — click to turn goal gating off";
  $("scenarioPicker").value = s.scenario;
  $("scheduler").value = s.scheduler;
  // When a plan or a preference picks the live cell's move (next.by names
  // it), the scheduler only chooses among moves rated the same: a tie-break.
  const sched = $("scheduler");
  const next = state.live?.next;
  const tieBreak = !!next && ![...sched.options].some(o => o.value === next.by);
  $("schedLabel").textContent = tieBreak ? "Tie-break" : "Scheduler";
  sched.parentElement.title = tieBreak
    ? `The ${next.by === "plan" ? "plan" : "workflow's preference"} picks each move; `
      + "this only chooses among moves it rates the same."
    : "Picks which of the allowed moves starts next.";
  const max = Math.max(0, s.event_count || 0);
  const scrub = $("scrub");
  scrub.max = max;
  // Anything but the live cell says so over the graph, with the way back.
  const banner = $("viewBanner");
  banner.classList.toggle("hidden", !state.example && state.scrubFrame === null);
  $("viewBannerText").textContent = state.example
    ? `Example, not the live cell — ${state.example.title}`
    : `The past, not the live cell — tick ${s.tick}, `
      + (state.scrubFrame === 0 ? "the start" : `after event #${state.scrubFrame - 1}`);
  if (state.example) {
    $("scrubLabel").textContent = "example";
  } else if (state.scrubFrame === null) {
    scrub.value = max;
    $("scrubLabel").textContent = "live";
  } else {
    scrub.value = state.scrubFrame;
    $("scrubLabel").textContent = state.scrubFrame === 0
      ? "initial"
      : `after event #${state.scrubFrame - 1}`;
  }
  // Pump buttons: Play runs the cell (the plan starts moves, time passes);
  // Let time pass only advances the clock. The one running says how to stop.
  const running = !!s.running;
  const withSched = !!s.with_scheduler;
  const inAuto = running && withSched;
  const inRun  = running && !withSched;
  $("btnAuto").textContent = inAuto ? "Pause ⏸" : "Play ▶";
  $("btnRun").textContent  = inRun  ? "Stop time ■" : "Let time pass ▶";
  $("btnRun").classList.toggle("primary", inRun);
}

async function scrubTo(frameIndex) {
  state.example = null;
  const max = state.live?.event_count ?? 0;
  if (frameIndex < 0 || frameIndex > max) {
    state.scrubFrame = null;
    state._historyFrame = null;
  } else {
    state.scrubFrame = frameIndex;
    state._historyFrame = await api.history(frameIndex - 1);
  }
  render();
}

// --------------------------------------------------------------------------- //
// Edit mode (drag layout)                                                     //
// --------------------------------------------------------------------------- //

function setupEditMode() {
  const svg = $("graph");
  let dragging = null;

  const toSvg = (ev) => {
    const pt = svg.createSVGPoint();
    pt.x = ev.clientX; pt.y = ev.clientY;
    return pt.matrixTransform(svg.getScreenCTM().inverse());
  };

  // Relay mouse events from document to the SVG so the drag stays alive
  // even when the cursor leaves the SVG area.
  const docMove = (ev) => {
    if (!dragging) return;
    svg.dispatchEvent(new MouseEvent("mousemove", {
      clientX: ev.clientX, clientY: ev.clientY, bubbles: false,
    }));
  };

  // End the current drag, flush layout, and release document-level listeners.
  const endDrag = () => {
    if (!dragging) return;
    dragging.node.classList.remove("dragging");
    dragging = null;
    fitView();
    flushLayout();
    document.removeEventListener("mousemove", docMove);
    document.removeEventListener("mouseup", endDrag);
  };

// Collect every node/graph ID that belongs to a group, recursively.
function _groupDescendantIds(net, groupId, seen) {
  seen = seen || new Set();
  const g = (net.groups || []).find(gr => gr.id === groupId);
  if (!g) return [];
  const ids = [];
  for (const cid of (g.children || [])) {
    if (seen.has(cid)) continue;
    seen.add(cid);
    ids.push(cid);
    // If child is itself a group, recurse.
    if ((net.groups || []).some(gr => gr.id === cid)) {
      ids.push(..._groupDescendantIds(net, cid, seen));
    }
  }
  return ids;
}

  svg.addEventListener("mousedown", (ev) => {
    if (!state.editMode) return;
    const node = ev.target.closest(".node");
    if (!node) return;
    ev.preventDefault();
    const id   = node.getAttribute("data-id");
    const kind = node.getAttribute("data-kind");
    const start = toSvg(ev);
    const liveNode = kind === "group" ? { layout: { x: start.x, y: start.y } } : nodeOf(state.live.net, id);
    if (!liveNode) return;
    dragging = {
      id, kind, node,
      origX: liveNode.layout.x, origY: liveNode.layout.y,
      startX: start.x, startY: start.y,
    };
    // For groups, collect all descendant IDs so we can move them as one.
    if (kind === "group" && state.live) {
      dragging.groupChildren = _groupDescendantIds(state.live.net, id);
    }
    node.classList.add("dragging");
    // Track across the document so the drag survives leaving the SVG.
    document.addEventListener("mousemove", docMove);
    document.addEventListener("mouseup", endDrag);
  });

  svg.addEventListener("mousemove", (ev) => {
    if (!dragging) return;
    const cur = toSvg(ev);
    const dx = cur.x - dragging.startX;
    const dy = cur.y - dragging.startY;
    if (dragging.kind === "group" && dragging.groupChildren) {
      // Move all group descendants by the drag delta.
      state.pendingLayout = state.pendingLayout || {};
      for (const cid of dragging.groupChildren) {
        const ref = nodeOf(state.live.net, cid);
        if (!ref) continue;
        // Recalculate from original + current delta each frame.
        const ox = state.pendingLayout[cid]?.origX ?? ref.layout.x;
        const oy = state.pendingLayout[cid]?.origY ?? ref.layout.y;
        ref.layout = { x: ox + dx, y: oy + dy };
        state.pendingLayout[cid] = { x: ox + dx, y: oy + dy, origX: ox, origY: oy };
      }
    } else {
      const x = dragging.origX + dx;
      const y = dragging.origY + dy;
      const nodeRef = nodeOf(state.live.net, dragging.id);
      nodeRef.layout = { x, y };
      state.pendingLayout = state.pendingLayout || {};
      state.pendingLayout[dragging.id] = { x, y };
    }
    render();
  });

  svg.addEventListener("mouseup", endDrag);
  svg.addEventListener("mouseleave", endDrag);
}

async function flushLayout() {
  if (!state.pendingLayout) return;
  const layouts = state.pendingLayout;
  state.pendingLayout = null;
  try { await api.layout(layouts); } catch (e) { console.warn("layout save failed", e); }
}

// --------------------------------------------------------------------------- //
// Actions                                                                     //
// --------------------------------------------------------------------------- //

async function fireTransition(id) {
  if (!state._sseConnected) { flash("Not connected"); return; }
  try {
    await api.fire(id);
  } catch (e) {
    flash(e.message, "warn");
  }
}

// --------------------------------------------------------------------------- //
// SSE                                                                         //
// --------------------------------------------------------------------------- //

let sse = null;
function connectSSE() {
  if (sse) sse.close();
  $("connStatus").className = "conn"; $("connStatus").textContent = "connecting";
  sse = new EventSource("/api/stream");
  sse.onopen = () => {
    state._sseConnected = true;
    _updateButtonStates();
  };
  sse.addEventListener("state", (msg) => {
    state._sseConnected = true;
    const snap = JSON.parse(msg.data);
    // Backend restarted underneath us (new process), or any client reset
    // the shared engine (generation bumped). The event log, animations and
    // SVG structure all derive from the generation that just died — drop
    // them and render the fresh snapshot from scratch.
    if ((state.sessionId && snap.session_id !== state.sessionId)
        || (state.generation != null && snap.generation !== state.generation)) {
      _resetTransientView();
    }
    state.sessionId = snap.session_id;
    state.generation = snap.generation;
    state.live = snap;
    // Re-apply any uncommitted drag positions so SSE does not snap nodes back.
    if (state.pendingLayout) {
      for (const [id, pos] of Object.entries(state.pendingLayout)) {
        const ref = nodeOf(state.live.net, id);
        if (ref) ref.layout = { x: pos.x, y: pos.y };
      }
    }
    $("connStatus").className = "conn live"; $("connStatus").textContent = "live";
    if (state.live.pump_error) {
      flash("simulation stopped: " + state.live.pump_error.split("\n")[0], "error");
    }
    render();
  });
  sse.onerror = () => {
    state._sseConnected = false;
    _updateButtonStates();
    $("connStatus").className = "conn dead"; $("connStatus").textContent = "reconnecting…";
    // EventSource auto-reconnects; we just reflect status.
  };
}

// --------------------------------------------------------------------------- //
// Wiring                                                                      //
// --------------------------------------------------------------------------- //

async function init() {
  state.scenarios = await api.scenarios();
  const picker = $("scenarioPicker");
  for (const sid of Object.keys(state.scenarios).sort()) {
    const opt = document.createElement("option");
    opt.value = sid; opt.textContent = state.scenarios[sid].name || sid;
    picker.appendChild(opt);
  }
  picker.addEventListener("change", async (ev) => {
    _resetTransientView();
    const r = await api.reset(ev.target.value);
    if (r && r.note) flash(r.note, "warn");
  });

  $("btnTick").addEventListener("click", () => api.tick());
  // A step that started nothing only let time pass; say so, and why.
  $("btnStep").addEventListener("click", async () => {
    const why = state.live?.next?.why;
    try {
      const r = await api.step();
      if (!r.fired) flash(`Nothing started — one tick passed${why ? `: ${why}` : ""}.`, "info");
    } catch (e) { flash(e.message, "warn"); }
  });
  $("btnReset").addEventListener("click", async () => {
    _resetTransientView();
    const r = await api.reset();
    if (r && r.note) flash(r.note, "warn");
  });
  // Play = scheduler fires + tick at interval; Let time pass = tick only.
  // Each button toggles its own mode; starting one stops the other (one
  // pump per session — multi-user state).
  $("btnAuto").addEventListener("click", () => {
    const live = state.live;
    const wantOn = !(live?.running && live.with_scheduler);
    api.pump({
      enabled: wantOn,
      with_scheduler: true,
      tick_ms: parseInt($("tickMs").value, 10),
    });
  });
  $("btnRun").addEventListener("click", () => {
    const live = state.live;
    const wantOn = !(live?.running && !live.with_scheduler);
    api.pump({
      enabled: wantOn,
      with_scheduler: false,
      tick_ms: parseInt($("tickMs").value, 10),
    });
  });
  $("btnLive").addEventListener("click", () => scrubTo(Infinity));
  $("btnBannerLive").addEventListener("click", () => scrubTo(Infinity));

  $("scheduler").addEventListener("change", (e) => api.sched(e.target.value));
  $("goalLabel").addEventListener("click", () => {
    if (!state._sseConnected) return;
    api.goalOverride(!(state.live && state.live.goal_override));
  });
  $("tickMs").addEventListener("input", (e) => {
    $("tickMsLabel").textContent = `${e.target.value} ms`;
  });
  $("tickMs").addEventListener("change", (e) => {
    if (state.live?.running) api.pump({ tick_ms: parseInt(e.target.value, 10) });
  });
  $("scrub").addEventListener("input", (e) => scrubTo(parseInt(e.target.value, 10)));

  const RES_LABELS = [["arcs: all", "Show all arcs"], ["arcs: no returns", "Show resources, hide returns"],
                      ["arcs: parts only", "Show part flow only"]];
  {
    const [label, title] = RES_LABELS[state.resState];
    const btn = $("toggleResources");
    btn.textContent = label;
    btn.title = title;
  }
  $("toggleResources").addEventListener("click", () => {
    state.resState = (state.resState + 1) % 3;
    const [label, title] = RES_LABELS[state.resState];
    const btn = $("toggleResources");
    btn.textContent = label;
    btn.title = title;
    render();
  });

  const ringsBox = $("toggleRings");   // absent on a page cached from before it existed
  if (ringsBox) {
    ringsBox.checked = state.rings;
    ringsBox.addEventListener("change", (e) => {
      state.rings = e.target.checked;
      writePref("petri.rings", state.rings ? "1" : "0");
      render();
    });
  }
  $("toggleEdit").addEventListener("change", async (e) => {
    state.editMode = e.target.checked;
    $("graph").classList.toggle("editing", state.editMode);
    if (!state.editMode) await flushLayout();
  });

  // A menu closes on a click anywhere outside it, as menus do.
  document.addEventListener("click", (ev) => {
    for (const d of document.querySelectorAll("details.menu[open]")) {
      if (!d.contains(ev.target)) d.open = false;
    }
  });

  $("btnSaveYaml").addEventListener("click", async () => {
    try {
      await _post("/api/layout/save-to-yaml");
      flash("Layout saved to YAML", "info");
    } catch (err) {
      flash(err.message, "warn");
    }
  });

  $("btnCompress").addEventListener("click", async () => {
    try {
      await _post("/api/layout/compress");
      flash("Layout history compressed", "info");
    } catch (err) {
      flash(err.message, "warn");
    }
  });

  // Click delegation on the stable SVG root — survives re-renders.
  $("graph").addEventListener("click", (ev) => {
    if (state.editMode) return;
    const node = ev.target.closest("[data-kind]");
    if (!node) return;
    const kind = node.getAttribute("data-kind");
    const id   = node.getAttribute("data-id");

    if (kind === "transition" || kind === "macro-child") {
      // A macro child carries its transition id separately; otherwise the
      // two behave identically.
      const tid = kind === "macro-child" ? node.getAttribute("data-tid") : id;
      const s = viewState();
      if (!s) return;
      const act = activityIndex(s);
      const canFire = act.isEnabled(tid) && canAct();
      if (canFire) {
        fireTransition(tid);
      } else if (act.isBlocked(tid)) {
        flash(`${nodeOf(s.net, tid)?.label || tid} is blocked: ${blockedWords(s, act.blockedMap.get(tid))}`, "warn");
        selectNode("transition", tid);
      } else {
        selectNode("transition", tid);
      }
    } else if (kind === "place") {
      selectNode("place", id);
    } else if (kind === "merge") {
      selectNode("merge", id);
    } else if (kind === "macro") {
      selectNode("macro", id);
    } else if (kind === "group" && state.closed.has(id)) {
      state.closed.delete(id);                     // open it in place
      render();
    } else if (kind === "group-toggle") {
      if (!state.closed.delete(id)) state.closed.add(id);
      render();
    } else if (kind === "group") {
      selectNode("group", id);
    }
  });

  // Fire/Advance/Confirm buttons — event delegation on stable containers.
  // One handler for both containers: the same actions, the same guard.
  function onInstanceAction(ev) {
    const btn = ev.target.closest("[data-action]");
    if (!btn) return;
    if (!canAct()) { flash(state._sseConnected ? "Viewing history — go live to act" : "Not connected"); return; }
    const call = { fire: () => api.fire(btn.dataset.tid),
                   complete: () => api.complete(btn.dataset.iid),
                   return: () => api.returnTokens(btn.dataset.iid) }[btn.dataset.action];
    if (call) call().catch(e => flash(e.message, "warn"));
  }
  $("transitionList").addEventListener("click", onInstanceAction);
  $("detailsBody").addEventListener("click", onInstanceAction);

  $("safetyBody")?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-show]");
    const summary = state.safety?.summary;
    if (!btn || !summary) return;
    let entry;
    if (btn.dataset.show === "batch") {
      const [si, i] = btn.dataset.index.split(":").map(Number);
      entry = summary.batch.sections[si].steps[i];
    } else {
      entry = summary[btn.dataset.show][Number(btn.dataset.index)];
    }
    state.example = {
      key: `${btn.dataset.show}:${btn.dataset.index}`,
      frame: entry.example,
      title: exampleTitle(btn.dataset.show, entry, state.live),
      next: btn.dataset.show === "batch" ? entry.move : null,
    };
    render();
  });

  // On a narrow screen the legend would cover most of the graph: it starts closed.
  if (window.matchMedia("(max-width: 800px)").matches) $("legend").open = false;
  $("legend").addEventListener("toggle", fitView);
  window.addEventListener("resize", fitView);

  setupEditMode();
  connectSSE();
}

init();


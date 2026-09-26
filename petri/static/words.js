// What a person reads about the net: sentences and short labels built from
// a snapshot, in the cell's words rather than the engine's. Kept out of
// app.js so it can be tested without a DOM.

// How long a move takes, before it starts. A device's command runs as long
// as the device takes, and a manual step until someone confirms, so those
// are named rather than counted.
export function moveDuration(t) {
  const phases = t.phases || [];
  const steps = phases.length > 1 ? [`${phases.length} steps`] : [];
  if (phases.some(p => p.command)) return [...steps, "on devices"].join(" · ");
  if (phases.some(p => p.manual)) return [...steps, "manual"].join(" · ");
  const ticks = phases.reduce((a, p) => a + Math.max(0, p.duration || 0), 0);
  return [...steps, `${ticks} tick${ticks === 1 ? "" : "s"}`].join(" · ");
}

// One term of a move's condition, in words. `labelOf` names a place as the
// graph does. The grammar (petri/net.py): `place`, `!place`, `?place.role`,
// `?place.role=id`, `?place.role.attr=value`, `?!…` for the negation,
// `$var.attr=value`, `$var id`, `?var`, `?!var`, `@goal VALUE`.
export function termWords(term, labelOf) {
  const t = term.trim();
  if (t.startsWith("@goal")) return `goal is ${t.slice(5).trim()}`;
  if (t.startsWith("$")) {
    const body = t.slice(1);
    const eq = body.indexOf("=");
    if (eq >= 0 && body.slice(0, eq).includes(".")) {
      const [v, attr] = body.slice(0, eq).split(".");
      return `${v} ${attr} is ${body.slice(eq + 1)}`;
    }
    const [v, id] = body.split(/\s+/, 2);
    return `${v} is ${id}`;
  }
  const not = t.startsWith("?!") || t.startsWith("!");
  const body = t.replace(/^\?!|^\?|^!/, "");
  // `place` and `!place` name a whole place — a subnet's ids have dots in
  // them (chuck.both); only a `?` term goes on to a role.
  if (!t.startsWith("?")) return (not ? "not " : "") + labelOf(body);
  if (!body.includes(".")) return not ? `no ${body}` : `a ${body}`;   // a binding variable
  const [place, role, ...rest] = body.split("=")[0].split(".");
  const value = body.includes("=") ? body.slice(body.indexOf("=") + 1) : null;
  const words = labelOf(place) + (rest.length ? `: ${role} ${rest.join(".")} is ${value}`
    : value ? ` holds ${value} as ${role}` : ` holds a ${role}`);
  return not ? `not ${words}` : words;
}

// A workflow predicate — terms joined by `,` (and) and `|` (or) — in words.
export function predicateWords(predicate, labelOf) {
  return predicate.split("|")
    .map(alt => alt.split(",").map(t => termWords(t, labelOf)).join(" and "))
    .join(", or ");
}

// Why the workflow blocks a move, in words. The sentences come from
// petri/safety.py — SafeSet.blocked() ("breaks …", "dooms the cell") and
// SafeSet.verdict() ("would break …", "would doom the cell: …") — and name
// rules in the YAML's ids; here they name places and moves as the graph
// does. A sentence of any other form is shown as it came.
export function reasonWords(reason, labelOf, moveLabel) {
  const p = (x) => predicateWords(x, labelOf);
  let m;
  if ((m = reason.match(/^(?:would break|breaks) never_fire (\S+) when (.+)$/)))
    return `would break the rule: never start ${moveLabel(m[1])} while ${p(m[2])}`;
  if ((m = reason.match(/^(?:would break|breaks) allow (\S+) only when (.+)$/)))
    return `would break the rule: start ${moveLabel(m[1])} only while ${p(m[2])}`;
  if ((m = reason.match(/^(?:would break|breaks) never (.+)$/)))
    return `would break the rule: never ${m[1].split(" & ").map(p).join("; never ")}`;
  if (/^(?:would doom|dooms) the cell/.test(reason))
    return "would jam the cell: after it, no part could be delivered";
  if (reason === "waits for a running instance to land first")
    return "waits for a running move to finish first";
  return reason;
}

// A token's short name: a resource's id, a part's label.
const nameOf = (tok) => tok.resource_id || tok.data?.label || "";

// The ways a move can start, from its enabled bindings: how many choices
// each input offers — "4 parts × 2 grippers". Hidden variables (a held
// resource, `_…`) and composites (their parts are counted) say nothing;
// an input with one choice is no choice.
export function waysWords(bindings) {
  const seen = new Map();                       // variable -> Set of token ids
  for (const b of bindings) {
    for (const [v, tok] of Object.entries(b.vars || {})) {
      if (v.startsWith("_") || (tok.parts && Object.keys(tok.parts).length)) continue;
      if (!seen.has(v)) seen.set(v, new Set());
      seen.get(v).add(tok.id);
    }
  }
  const choices = [...seen].filter(([, ids]) => ids.size > 1)
    .map(([v, ids]) => `${ids.size} ${v}s`);
  return choices.length ? choices.join(" × ")
    : bindings.length > 1 ? `${bindings.length} ways` : "";
}

// One event of the log, as a line: what happened to which move, and with
// what. `moveOf` names the move an instance belongs to — phase and failure
// events carry only the instance.
export function eventWords(e, labelOf, moveOf) {
  const p = e.payload || {};
  const move = labelOf(p.transition_id || moveOf(p.instance_id) || "?");
  const taken = Object.entries(p.binding || {})
    .filter(([v]) => !v.startsWith("_")).map(([, tok]) => nameOf(tok)).filter(Boolean);
  switch (e.type) {
    case "transition_fired":     return `started ${move}` + (taken.length ? ` (${taken.join(", ")})` : "");
    case "transition_completed": return `finished ${move}`;
    case "phase_advanced":       return `${move}: step ${p.phase}`;
    case "transition_failed":    return `${move} failed: ${p.reason}`;
    case "tokens_returned":      return `${move}: its tokens went back`;
    default:                     return `${e.type} ${move}`;
  }
}

// The name drawn inside a token, three characters at most: a resource's id,
// a part's label. A longer id keeps its last segment — CNC_A and CNC_B are
// "A" and "B", not both "CNC"; the colour already says CNC. An anonymous
// part says nothing, its shade already says its state, and a by-product (an
// offcut) says nothing either: "off" read as a switch. A composite is named
// by the resources it holds — "V1" for a vise however loaded — since its
// own id is an arbitrary hash.
export function shortName(tok) {
  if (tok.parts && Object.keys(tok.parts).length) {
    const held = Object.values(tok.parts).map(p => p.resource_id).filter(Boolean);
    return held.length ? fitName(held[0]) : shortName(Object.values(tok.parts)[0]);
  }
  return fitName(tok.resource_id || tok.data?.label || "");
}

function fitName(name) {
  if (name.length <= 3) return name;
  const last = name.split(/[_\-. ]/).pop();
  return (last && last.length <= 3 ? last : name).slice(0, 3);
}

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

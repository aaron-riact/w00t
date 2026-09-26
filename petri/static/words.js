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

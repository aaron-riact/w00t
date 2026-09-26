// Pure lookups over a snapshot's net structure. Kept out of app.js so it
// can be imported and tested without a DOM.
//
// Node lookup is the hot path: every arc and every place goes through
// nodeOf() on every render. A linear scan of four arrays per lookup makes
// rendering O(n²) in the net size, so each net gets a single id→node index,
// built once per snapshot and reused for the whole render.

const NODE_INDEX = new WeakMap();

export function nodeIndex(net) {
  let idx = NODE_INDEX.get(net);
  if (!idx) {
    idx = new Map();
    for (const p of net.places) idx.set(p.id, p);
    for (const m of (net.merges || [])) idx.set(m.id, m);
    for (const t of net.transitions) idx.set(t.id, t);
    for (const m of (net.macro_transitions || [])) idx.set(m.id, m);
    NODE_INDEX.set(net, idx);
  }
  return idx;
}

export function nodeOf(net, id) {
  return nodeIndex(net).get(id);
}

// Marking for a place: either the live snapshot's place.tokens or a
// history frame's overlay marking.
export function markingFor(s, placeId) {
  if (s._historyMarking) return s._historyMarking[placeId] || [];
  const p = nodeOf(s.net, placeId);
  return p ? p.tokens : [];
}

// The set of transition ids that render inside a macro box rather than as
// standalone nodes.
export function macroChildIds(net) {
  const ids = new Set();
  for (const m of (net.macro_transitions || [])) {
    for (const cid of m.children) ids.add(cid);
  }
  return ids;
}

// The macro id that owns *tid*, or null if *tid* is not a macro child.
export function macroOf(net, tid) {
  for (const m of (net.macro_transitions || [])) {
    if (m.children.includes(tid)) return m.id;
  }
  return null;
}

export function isArcHidden(arc, resState) {
  return (resState >= 1 && arc.is_return)
      || (resState >= 2 && arc.is_resource);
}

// Which closed group each node is drawn inside: node id -> group id, for
// every node (and nested group) inside a closed group. A closed group
// inside another closed group is drawn inside the outer one. A node that
// is in no closed group is absent: it is drawn as itself.
export function closedOwners(net, closed) {
  const groups = new Map((net.groups || []).map(g => [g.id, g]));
  const inside = (gid, seen = new Set()) => {
    for (const cid of (groups.get(gid)?.children || [])) {
      if (seen.has(cid)) continue;
      seen.add(cid);
      if (groups.has(cid)) inside(cid, seen);
    }
    return seen;
  };
  const owner = new Map();
  const outermost = [...closed].filter(gid => groups.has(gid)
    && ![...closed].some(o => o !== gid && inside(o).has(gid)));
  for (const gid of outermost) for (const cid of inside(gid)) owner.set(cid, gid);
  return owner;
}

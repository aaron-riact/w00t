// One-pass activity index over a snapshot's instances and enabled set.
//
// The render pass needs the same derived state in four places (arcs,
// transitions, macros, and the click handler): which transitions are
// enabled, which are running, which are failed, and which a workflow holds
// back (`s.held`: transition id -> why). Building it once here
// instead of re-scanning s.instances / s.enabled in each _update* keeps
// rendering O(n) rather than O(4n) and keeps the logic dribble-free.
//
// The result is keyed by transition id and consumed read-only.

export function activityIndex(s) {
  const enabledSet = new Set((s.enabled || []).map(e => e.transition_id));

  const runningByTr = new Map();   // transition_id -> running instances []
  const failedSet   = new Set();
  const runningSet  = new Set();
  for (const i of (s.instances || [])) {
    if (i.state === "running") {
      if (!runningByTr.has(i.transition_id)) runningByTr.set(i.transition_id, []);
      runningByTr.get(i.transition_id).push(i);
      runningSet.add(i.transition_id);
    }
    if (i.state === "failed") failedSet.add(i.transition_id);
  }

  // A held transition is one the physics allows but the workflow refuses:
  // it is shown, with its reason, and never fired.
  const heldMap = new Map(Object.entries(s.held || {}));

  // A transition is enabled only if it appears in the enabled set, is not
  // currently running (a running instance owns its transition), and is
  // not held back.
  const isEnabled = (tid) =>
    enabledSet.has(tid) && !runningSet.has(tid) && !heldMap.has(tid);
  const isHeld = (tid) => heldMap.has(tid) && !runningSet.has(tid);

  return { enabledSet, runningSet, runningByTr, failedSet, heldMap, isEnabled, isHeld };
}

// Does any child transition of the given macro have an enabled or running
// instance? Used to highlight a macro box and the arcs touching it.
export function macroHasActive(macro, act) {
  if (!macro) return false;
  for (const cid of macro.children) {
    if (act.enabledSet.has(cid) || act.runningSet.has(cid)) return true;
  }
  return false;
}

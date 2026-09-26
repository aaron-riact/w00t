import { test } from "node:test";
import assert from "node:assert";
import { activityIndex, macroHasActive } from "../../petri/static/activity-index.js";

const snap = (instances = [], enabled = [], macro_transitions = []) => ({
  instances,
  enabled,
  net: { macro_transitions },
});

test("activityIndex: empty snapshot yields empty sets", () => {
  const act = activityIndex(snap());
  assert.equal(act.enabledSet.size, 0);
  assert.equal(act.runningSet.size, 0);
  assert.equal(act.runningByTr.size, 0);
  assert.equal(act.failedSet.size, 0);
  assert.equal(act.isEnabled("x"), false);
});

test("activityIndex: enabled set collects transition ids", () => {
  const act = activityIndex(snap([], [
    { transition_id: "t1" }, { transition_id: "t2" },
  ]));
  assert.equal(act.isEnabled("t1"), true);
  assert.equal(act.isEnabled("t2"), true);
  assert.equal(act.isEnabled("t3"), false);
});

test("activityIndex: running instances group by transition and block enabled", () => {
  const i1 = { state: "running", transition_id: "t1" };
  const i2 = { state: "running", transition_id: "t1" };
  const act = activityIndex(
    snap([i1, i2], [{ transition_id: "t1" }, { transition_id: "t2" }]));
  // t1 is running so it is not enabled even though it appears in enabled.
  assert.equal(act.isEnabled("t1"), false);
  assert.equal(act.runningByTr.get("t1").length, 2);
  assert.ok(act.runningSet.has("t1"));
  assert.equal(act.isEnabled("t2"), true);
});

test("activityIndex: runningByTr preserves insertion order of instances", () => {
  const a = { state: "running", transition_id: "t1", id: "a" };
  const b = { state: "running", transition_id: "t1", id: "b" };
  const act = activityIndex(snap([a, b]));
  assert.deepEqual(act.runningByTr.get("t1"), [a, b]);
});

test("activityIndex: failed instances recorded but do not gate enabled", () => {
  const act = activityIndex(snap(
    [{ state: "failed", transition_id: "t1" }],
    [{ transition_id: "t1" }]));
  assert.ok(act.failedSet.has("t1"));
  assert.equal(act.isEnabled("t1"), true);
});

test("activityIndex: non-running, non-failed states are ignored", () => {
  const act = activityIndex(snap([
    { state: "waiting", transition_id: "t1" },
    { state: "done", transition_id: "t2" },
  ]));
  assert.equal(act.runningSet.size, 0);
  assert.equal(act.failedSet.size, 0);
});

test("macroHasActive: active when any child is enabled or running", () => {
  const macro = { children: ["c1", "c2"] };
  const idle = activityIndex(snap());
  const running = activityIndex(snap([{ state: "running", transition_id: "c1" }]));
  const enabled = activityIndex(snap([], [{ transition_id: "c2" }]));
  assert.equal(macroHasActive(macro, idle), false);
  assert.equal(macroHasActive(macro, running), true);
  assert.equal(macroHasActive(macro, enabled), true);
});

test("macroHasActive: no children is inactive", () => {
  assert.equal(macroHasActive({ children: [] }, activityIndex(snap())), false);
});
test("activityIndex: a blocked transition is shown blocked, never enabled", () => {
  const act = activityIndex({
    ...snap([], [{ transition_id: "t1" }, { transition_id: "t2" }]),
    blocked: { t1: "would doom the cell: holding G1[semi] G2[semi]" },
  });
  assert.equal(act.isEnabled("t1"), false);
  assert.equal(act.isBlocked("t1"), true);
  assert.equal(act.blockedMap.get("t1"), "would doom the cell: holding G1[semi] G2[semi]");
  assert.equal(act.isEnabled("t2"), true);
  assert.equal(act.isBlocked("t2"), false);
});

test("activityIndex: a running instance owns its transition, blocked or not", () => {
  const act = activityIndex({
    ...snap([{ state: "running", transition_id: "t1" }], [{ transition_id: "t1" }]),
    blocked: { t1: "waits for a running instance to land first" },
  });
  assert.equal(act.isBlocked("t1"), false);
  assert.equal(act.isEnabled("t1"), false);
});

test("activityIndex: next marks the move the pump's next step fires", () => {
  const act = activityIndex({
    ...snap([], [{ transition_id: "t1" }, { transition_id: "t2" }]),
    next: { transition: "t2", among: ["t2"], by: "throughput", why: "the throughput plan's best move" },
  });
  assert.equal(act.isNext("t2"), true);
  assert.equal(act.isNext("t1"), false);
  assert.equal(act.isCandidate("t1"), false);
});

test("activityIndex: random choice marks only the candidates", () => {
  const act = activityIndex({
    ...snap([], [{ transition_id: "t1" }, { transition_id: "t2" }]),
    next: { transition: null, among: ["t1", "t2"], by: "random", why: "random choice: any of 2" },
  });
  assert.equal(act.isNext("t1"), false);
  assert.equal(act.isCandidate("t1"), true);
  assert.equal(act.isCandidate("t2"), true);
});

import { test } from "node:test";
import assert from "node:assert";
import { freshTransient } from "../../petri/static/transient.js";

test("freshTransient starts every collection empty", () => {
  const t = freshTransient();
  assert.equal(t.lastEventSeq, -1);
  assert.equal(t.accumulatedMaxSeq, -1);
  assert.equal(t.accumulatedEvents.length, 0);
  assert.equal(t.transitionOrder.length, 0);
  assert.equal(t.pendingHeld.size, 0);
  assert.equal(t.pendingProduced.size, 0);
  assert.equal(t.tcpSeen.size, 0);
  assert.equal(t.cmdSeen.size, 0);
  assert.equal(t.cmdDone.size, 0);
  assert.equal(t.bootstrapping, false);
});

test("each freshTransient() call returns independent collections", () => {
  const a = freshTransient();
  const b = freshTransient();
  a.accumulatedEvents.push({ seq: 1 });
  a.pendingHeld.add("x");
  a.pendingProduced.set("p", new Set());
  a.transitionOrder.push("t");
  a.cmdSeen.set("d", {});
  assert.equal(b.accumulatedEvents.length, 0);
  assert.equal(b.pendingHeld.size, 0);
  assert.equal(b.pendingProduced.size, 0);
  assert.equal(b.transitionOrder.length, 0);
  assert.equal(b.cmdSeen.size, 0);
});

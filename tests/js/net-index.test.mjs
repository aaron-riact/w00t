import { test } from "node:test";
import assert from "node:assert";
import {
  nodeOf, nodeIndex, markingFor, macroChildIds, macroOf, isArcHidden, closedOwners,
} from "../../petri/static/net-index.js";

const net = () => ({
  places: [{ id: "p1", tokens: [{ id: "t1" }] }, { id: "p2", tokens: [] }],
  merges: [{ id: "m1" }],
  transitions: [{ id: "tr1", phases: [] }],
  macro_transitions: [{ id: "mac1", children: ["tr2", "tr3"] }],
});

test("nodeIndex builds one entry per node kind", () => {
  const idx = nodeIndex(net());
  assert.equal(idx.size, 5);
  for (const id of ["p1", "p2", "m1", "tr1", "mac1"]) assert.ok(idx.has(id));
});

test("nodeOf resolves every node kind and returns undefined for unknown", () => {
  const n = net();
  assert.equal(nodeOf(n, "p1").id, "p1");
  assert.equal(nodeOf(n, "m1").id, "m1");
  assert.equal(nodeOf(n, "tr1").id, "tr1");
  assert.equal(nodeOf(n, "mac1").id, "mac1");
  assert.equal(nodeOf(n, "nope"), undefined);
});

test("nodeIndex is memoized per net object", () => {
  const n = net();
  assert.equal(nodeIndex(n), nodeIndex(n));
});

test("nodeIndex is rebuilt for a fresh net object", () => {
  const a = net();
  const b = net();
  assert.notEqual(nodeIndex(a), nodeIndex(b));
});

test("markingFor reads place tokens from the live snapshot", () => {
  assert.equal(markingFor({ net: net() }, "p1").length, 1);
  assert.equal(markingFor({ net: net() }, "p2").length, 0);
  assert.equal(markingFor({ net: net() }, "unknown").length, 0);
});

test("markingFor prefers the history marking overlay when scrubbing", () => {
  const s = { net: net(), _historyMarking: { p1: [{ id: "old" }] } };
  assert.deepEqual(markingFor(s, "p1"), [{ id: "old" }]);
});

test("macroChildIds collects every child of every macro", () => {
  const ids = macroChildIds(net());
  assert.ok(ids.has("tr2"));
  assert.ok(ids.has("tr3"));
  assert.equal(ids.size, 2);
});

test("macroOf returns the owning macro id, or null", () => {
  const n = net();
  assert.equal(macroOf(n, "tr2"), "mac1");
  assert.equal(macroOf(n, "tr1"), null);
  assert.equal(macroOf({}, "tr2"), null);
});

test("isArcHidden: returns hide at resState 1, resource at resState 2", () => {
  const ret = { is_return: true };
  const res = { is_resource: true };
  assert.equal(isArcHidden(ret, 0), false);
  assert.equal(isArcHidden(ret, 1), true);
  assert.equal(isArcHidden(res, 1), false);
  assert.equal(isArcHidden(res, 2), true);
});

test("closedOwners maps each node in a closed group to that group", () => {
  const n = { groups: [
    { id: "chuck", children: ["chuck.both", "chuck.insert"] },
    { id: "cell",  children: ["door", "chuck"] },
    { id: "other", children: ["x"] },
  ] };
  assert.deepEqual([...closedOwners(n, new Set(["chuck"]))],
                   [["chuck.both", "chuck"], ["chuck.insert", "chuck"]]);
  // Nested and both closed: the outer box holds everything.
  const both = closedOwners(n, new Set(["chuck", "cell"]));
  assert.equal(both.get("chuck.insert"), "cell");
  assert.equal(both.get("chuck"), "cell");
  assert.equal(both.get("x"), undefined);            // open group: drawn as itself
  assert.equal(closedOwners(n, new Set(["gone"])).size, 0);
});

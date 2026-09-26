import { test } from "node:test";
import assert from "node:assert";
import { buildPalette, inkOn, PART_RAMP, PART_DEFAULT, RESOURCE_HUES, RESOURCE_OVERFLOW,
         BY_PRODUCT } from "../../petri/static/palette.js";

const res = (resource_type, resource_id) => ({ resource_type, resource_id, kind: `resource:${resource_type}` });
const part = (state) => ({ kind: "part", data: state ? { state } : {} });

const torquestation = {
  net: {
    part_states: ["raw", "semi", "done"],
    places: [
      { id: "station", tokens: [{ kind: "composite", parts: { vise: res("vise", "V1") } }] },
      { id: "gripper_free", tokens: [res("gripper", "G1"), res("gripper", "G2")] },
    ],
  },
  // The robot is inside a running instance: it still gets its colour.
  instances: [{ state: "running", consumed: [res("robot", "R1")] }],
};

test("palette: parts shade from darkest to lightest by the net's state order", () => {
  const { colourOf } = buildPalette(torquestation);
  assert.equal(colourOf(part("raw")), PART_RAMP[0]);
  assert.equal(colourOf(part("semi")), PART_RAMP[3]);
  assert.equal(colourOf(part("done")), PART_RAMP[6]);
  assert.equal(colourOf(part(null)), PART_DEFAULT);
  assert.equal(colourOf(part("mystery")), PART_DEFAULT);
});

test("palette: resource types take the validated hues alphabetically", () => {
  const { colourOf } = buildPalette(torquestation);
  assert.equal(colourOf(res("gripper", "G2")), RESOURCE_HUES[0]);
  assert.equal(colourOf(res("robot", "R1")), RESOURCE_HUES[1]);   // found in an instance
  assert.equal(colourOf(res("vise", "V2")), RESOURCE_HUES[2]);    // found inside a composite
});

test("palette: a vise, a robot and a semi part no longer share a colour", () => {
  const { colourOf } = buildPalette(torquestation);
  const colours = [res("vise", "V1"), res("robot", "R1"), res("gripper", "G1"), part("semi")].map(colourOf);
  assert.equal(new Set(colours).size, 4);
});

test("palette: a fourth resource type falls back to grey", () => {
  const s = { net: { part_states: [], places: [{ id: "p", tokens: [
    res("a", "1"), res("b", "1"), res("c", "1"), res("d", "1")] }] }, instances: [] };
  assert.equal(buildPalette(s).colourOf(res("d", "1")), RESOURCE_OVERFLOW);
});

test("inkOn: labels read on dark and light fills alike", () => {
  assert.equal(inkOn(PART_RAMP[0]), "#ffffff");   // raw: dark blue
  assert.equal(inkOn(PART_RAMP[6]), "#0b0b0b");   // done: light blue
});

import { containment } from "../../petri/static/palette.js";

test("containment: a loaded vise is a vise ring around its part", () => {
  const { rings, contents } = containment({ kind: "composite", parts: { vise: res("vise", "V1"), part: part("semi") } });
  assert.deepEqual(rings.map(r => r.resource_id), ["V1"]);
  assert.deepEqual(contents.map(p => p.data.state), ["semi"]);
});

test("containment: an empty vise and a free gripper are rings holding nothing", () => {
  assert.deepEqual(containment({ kind: "composite", parts: { vise: res("vise", "V2") } }).contents, []);
  const free = containment(res("gripper", "G1"));
  assert.deepEqual([free.rings.length, free.contents.length], [1, 0]);
});

test("containment: nesting flattens — a robot carrying a gripper holding a part", () => {
  const held = { kind: "composite", parts: {
    robot: res("robot", "R1"),
    held: { kind: "composite", parts: { gripper: res("gripper", "G2"), part: part("done") } },
  } };
  const { rings, contents } = containment(held);
  assert.deepEqual(rings.map(r => r.resource_id), ["R1", "G2"]);
  assert.deepEqual(contents.map(p => p.data.state), ["done"]);
});

test("containment: a plain part is a disc, no rings", () => {
  const { rings, contents } = containment(part("raw"));
  assert.deepEqual([rings.length, contents.length], [0, 1]);
});

import { centre } from "../../petri/static/palette.js";

test("centre: a part in a gripper is named by the part, not the gripper", () => {
  const held = { kind: "composite", parts: { gripper: res("gripper", "G1"),
                                             part: { kind: "part", data: { label: "P1", state: "raw" } } } };
  assert.equal(centre(held).data.label, "P1");
});

test("centre: a ring holding nothing is named by the ring", () => {
  assert.equal(centre({ kind: "composite", parts: { vise: res("vise", "V2") } }).resource_id, "V2");
  assert.equal(centre(res("gripper", "G2")).resource_id, "G2");
});

test("centre: nested rings name the innermost thing", () => {
  const tok = { kind: "composite", parts: {
    robot: res("robot", "R1"),
    held: { kind: "composite", parts: { gripper: res("gripper", "G2") } },
  } };
  assert.equal(centre(tok).resource_id, "G2");   // nothing held: the inner ring
});

test("palette: a by-product is its own dim slate, never a part's blue", () => {
  const { colourOf } = buildPalette(torquestation);
  assert.equal(colourOf({ kind: "offcut", parts: {}, data: {} }), BY_PRODUCT);
  assert.equal(colourOf({ kind: "token", data: {} }), PART_DEFAULT);   // a plain token is a workpiece
});

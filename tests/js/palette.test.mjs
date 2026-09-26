import { test } from "node:test";
import assert from "node:assert";
import { buildPalette, inkOn, PART_RAMP, PART_DEFAULT, RESOURCE_HUES, RESOURCE_OVERFLOW }
  from "../../petri/static/palette.js";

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

import { test } from "node:test";
import assert from "node:assert";
import { moveDuration } from "../../petri/static/words.js";

const phase = (duration, extra = {}) => ({ name: "p", duration, manual: false, ...extra });

test("a timed move says how many ticks it takes", () => {
  assert.equal(moveDuration({ phases: [phase(8)] }), "8 ticks");
  assert.equal(moveDuration({ phases: [phase(1)] }), "1 tick");
  assert.equal(moveDuration({ phases: [phase(1), phase(2), phase(3)] }), "3 steps · 6 ticks");
});

test("a device's or an operator's step is named, not counted", () => {
  const cmd = { command: { device: "arm", name: "moveL" } };
  assert.equal(moveDuration({ phases: [phase(1, cmd), phase(1, cmd)] }), "2 steps · on devices");
  assert.equal(moveDuration({ phases: [phase(0, { manual: true })] }), "manual");
});

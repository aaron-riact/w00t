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

test("each condition term reads as the graph names it", async () => {
  const { termWords } = await import("../../petri/static/words.js");
  const labels = { door_closed: "door closed", in_chuck: "in chuck",
                   "chuck.both": "gripped + held (chuck)", station: "station" };
  const w = (t) => termWords(t, id => labels[id] || id);
  assert.equal(w("door_closed"), "door closed");
  assert.equal(w("!in_chuck"), "not in chuck");
  assert.equal(w("$part.state=raw"), "part state is raw");
  assert.equal(w("$vise V1"), "vise is V1");
  assert.equal(w("!chuck.both"), "not gripped + held (chuck)");   // a subnet's place
  assert.equal(w("?station.vise"), "station holds a vise");
  assert.equal(w("?!in_chuck.part=P1"), "not in chuck holds P1 as part");
  assert.equal(w("?in_chuck.part.state=op1"), "in chuck: part state is op1");
  assert.equal(w("?part"), "a part");
  assert.equal(w("@goal FEED_V1"), "goal is FEED_V1");
});

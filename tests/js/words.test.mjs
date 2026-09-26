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

test("a blocked move's reason names places and moves as the graph does", async () => {
  const { reasonWords, predicateWords } = await import("../../petri/static/words.js");
  const labels = { in_chuck: "in chuck", chuck_open: "chuck open", clamp: "clamp chuck" };
  const labelOf = id => labels[id] || id;
  const r = (x) => reasonWords(x, labelOf, labelOf);
  assert.equal(predicateWords("in_chuck, chuck_open | !in_chuck", labelOf),
               "in chuck and chuck open, or not in chuck");
  assert.equal(r("breaks never in_chuck, chuck_open"),
               "would break the rule: never in chuck and chuck open");
  assert.equal(r("would break never in_chuck, chuck_open & chuck_open"),
               "would break the rule: never in chuck and chuck open; never chuck open");
  assert.equal(r("breaks never_fire clamp when !in_chuck"),
               "would break the rule: never start clamp chuck while not in chuck");
  assert.equal(r("would break allow clamp only when in_chuck"),
               "would break the rule: start clamp chuck only while in chuck");
  assert.equal(r("dooms the cell"), "would jam the cell: after it, no part could be delivered");
  assert.equal(r("would doom the cell: arm_out R1 · …"),
               "would jam the cell: after it, no part could be delivered");
  assert.equal(r("something new"), "something new");
});

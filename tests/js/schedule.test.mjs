import { test } from "node:test";
import assert from "node:assert";
import { followSchedule } from "../../petri/static/schedule.js";

const rows = [{ move: "pick", tick: 0 }, { move: "open_door", tick: 3 }, { move: "enter", tick: 4 }];

test("a cell that did the schedule's first moves at their ticks is on it", () => {
  assert.deepEqual(followSchedule(rows, [], 0), { done: 0, state: "on", late: 0 });
  assert.deepEqual(followSchedule(rows, [{ move: "pick", tick: 0 }], 2),
                   { done: 1, state: "on", late: 0 });
});

test("time that passed without the next move makes the cell late", () => {
  assert.deepEqual(followSchedule(rows, [{ move: "pick", tick: 0 }], 12),
                   { done: 1, state: "on", late: 9 });
});

test("a different move, or the same one at another tick, leaves the schedule", () => {
  assert.deepEqual(followSchedule(rows, [{ move: "open_door", tick: 0 }], 1), {
    done: 0, state: "left", got: { move: "open_door", tick: 0 }, want: { move: "pick", tick: 0 },
  });
  assert.equal(followSchedule(rows, [{ move: "pick", tick: 0 }, { move: "open_door", tick: 12 }], 13).state,
               "left");
});

test("every move done is the end of the run", () => {
  const all = rows.map(r => ({ ...r }));
  assert.deepEqual(followSchedule(rows, all, 20), { done: 3, state: "finished" });
});

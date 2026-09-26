// Where the live cell stands against "This run" — the plan's schedule from
// the start. The live moves are the event log's `transition_fired` events;
// the cell is on the schedule while each one is the schedule's next move,
// at its tick. Kept out of app.js so it can be tested without a DOM.
//
//   rows   the schedule's moves in order: [{move, tick}]
//   fired  the live moves in order:       [{move, tick}]
//   tick   the live clock
//
// Returns {done, state, …}: `done` moves of the schedule are behind the
// cell; `state` is "on" (and `late` ticks behind the next move's tick, 0 if
// not), "left" (with the live move and the schedule's, where they parted),
// or "finished".
export function followSchedule(rows, fired, tick) {
  for (let i = 0; i < fired.length; i++) {
    const want = rows[i], got = fired[i];
    if (!want || want.move !== got.move || want.tick !== got.tick) {
      return { done: i, state: "left", got, want: want || null };
    }
  }
  const done = fired.length;
  if (done >= rows.length) return { done, state: "finished" };
  return { done, state: "on", late: Math.max(0, tick - rows[done].tick) };
}

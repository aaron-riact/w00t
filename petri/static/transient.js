// The transient-view state: everything that derives from a specific engine
// generation and dies on scenario change / backend restart.
//
// _resetTransientView() replaces the whole object with freshTransient(), so
// "what survives a reset" is one glance at this list: event-log accumulation,
// in-flight token/arc animations, device standing-state memory (TCP chips,
// held "done" bars), and the transition-list insertion order. Everything in
// here is derived and rebuilt from the next snapshot.

export function freshTransient() {
  return {
    lastEventSeq: -1,           // highest event seq we've processed
    pendingHeld: new Set(),     // instance IDs whose held token is animating in
    pendingProduced: new Map(), // placeId -> Set of token IDs animating out
    accumulatedEvents: [],      // full event log, grown from SSE deltas
    accumulatedMaxSeq: -1,      // highest seq appended to the log
    bootstrapping: false,       // one-time /api/events backfill in flight
    transitionOrder: [],        // stable insertion order for the transition list
    tcpSeen: new Map(),         // device id -> {tcp, at}
    cmdSeen: new Map(),         // device id -> {key, cmd, err}
    cmdDone: new Map(),         // device id -> {at, cmd}
  };
}

"""Run a Session to stdout — the other harness over `petri.runtime`.

The web server exists to be looked at. When the question is only "what does
this net do", a port, an SSE stream and a browser are all overhead, and the
answer has to be recovered by grepping uvicorn's log. This runs the same
Session with the same pump and prints the event log as it fills.

    python -m petri --headless --scenario torquestation_condensed --world

Every engine-shaping flag means the same thing here as it does under the
server; only --host/--port/--reload are the server's own.
"""
from __future__ import annotations

import asyncio
import sys
from typing import Any, Dict, List, Optional, TextIO

from .runtime import Session, pump_loop

# A headless run has no client to render for, so the pump can go as fast as
# the devices allow. Command phases still take their declared duration.
TICK_MS = 10

# One line per event, keyed by type. Anything else prints its payload raw.
_DETAIL = {
    "transition_fired": lambda p: f"{p['transition_id']}  [{p.get('phase') or '-'}]",
    "phase_advanced": lambda p: f"#{p['phase_index']}  [{p.get('phase') or '-'}]",
    "transition_completed": lambda p: "{}  → {}".format(
        p["transition_id"],
        ", ".join(f"{o['place']}/{o['token']['id']}" for o in p["produced"]) or "-",
    ),
    "transition_failed": lambda p: p.get("reason", ""),
}


def format_event(event: Dict[str, Any]) -> str:
    detail = _DETAIL.get(event["type"])
    body = detail(event["payload"]) if detail else str(event["payload"])
    return f"{event['seq']:>4}  t={int(event['t']):<4} {event['type']:<21} {body}"


def _drain(session: Session, seen: int, out: TextIO) -> int:
    """Print events appended since `seen`; return the new watermark.

    Read without the session lock: the log is append-only, so the worst a
    concurrent write can do is leave an event for the next pass.
    """
    events: List[Dict[str, Any]] = session.engine.events.to_list()
    for event in events[seen:]:
        print(format_event(event), file=out, flush=True)
    return len(events)


async def run(
    session: Session,
    *,
    max_steps: Optional[int] = None,
    tick_ms: int = TICK_MS,
    out: TextIO = sys.stdout,
) -> int:
    """Pump `session` to idle, streaming its event log to `out`.

    Returns the number of events recorded. The pump is the server's pump —
    a headless run and an Auto run produce the same trace.
    """
    session.running = True
    session.with_scheduler = True
    session.tick_ms = tick_ms

    pump = asyncio.create_task(pump_loop(session, max_steps=max_steps))
    seen = 0
    while not pump.done():
        seen = _drain(session, seen, out)
        await asyncio.sleep(tick_ms / 2000.0)
    await pump
    seen = _drain(session, seen, out)

    if session.pump_error:
        print(session.pump_error, file=sys.stderr)
    return seen


def summarise(session: Session, out: TextIO = sys.stdout) -> None:
    """Print the marking the run came to rest on.

    Reads the places directly rather than through `engine.snapshot()`, which
    drains the pending-event buffer the SSE stream feeds on.
    """
    engine = session.engine
    print(f"\n  tick {engine.clock} · {len(engine.events)} events "
          f"· phases from {session.phase_driver.source_name}", file=out)
    for place_id, place in sorted(engine.net.places.items()):
        if place.tokens:
            print(f"    {place_id:<20} {len(place.tokens):>2}  "
                  f"{' '.join(t.id for t in place.tokens)}", file=out)

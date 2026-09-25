"""`python -m petri` — start the web server, or run a scenario headless."""
from __future__ import annotations
import argparse
import asyncio
import sys

import yaml

from .runtime import PhaseDriver, Session, SessionConfig
from .safety import list_workflows
from .scenarios import list_scenarios, load_scenario


def _describe(path) -> str:
    try:
        raw = yaml.safe_load(path.read_text()) or {}
        desc = str(raw.get("description", "") or "")
        return desc.splitlines()[0] if desc else ""
    except Exception:
        return ""


def _build_world_phase_driver(
    scenario_id: str, parts: int | None,
    machine_duration: float | None = None,
    arm_duration: float | None = None,
    gripper_duration: float | None = None,
    ) -> PhaseDriver | None:
    """Create a WorldPhaseDriver from a scenario file and CLI flags.

    A net with no `world:` block has no world model, so there is nothing to
    run against: return None and --world is a no-op for it.
    """
    from world import Part
    from world.factory import build_driver

    net = load_scenario(list_scenarios()[scenario_id])
    if not net.world_spec:
        return None
    src_place = net.places.get("source")
    n_parts = parts if parts is not None else (len(src_place.tokens) if src_place else 4)
    raw_parts = [Part(f"p{i+1}") for i in range(n_parts)]
    return build_driver(
        net.world_spec,
        parts=raw_parts,
        machine_duration=machine_duration,
        arm_duration=arm_duration,
        gripper_duration=gripper_duration,
    )


def main() -> None:
    scenarios = list_scenarios()
    options = sorted(scenarios)
    default = "machine_tending" if "machine_tending" in scenarios else options[0]
    descriptions = {sid: _describe(scenarios[sid]) for sid in options}
    epilog = "available scenarios:\n" + "\n".join(
        f"  {sid:<18} {descriptions[sid]}" for sid in options
    )
    parser = argparse.ArgumentParser(
        prog="python -m petri",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=epilog,
    )
    parser.add_argument(
        "--headless", action="store_true",
        help="run the scenario to completion on stdout and exit — no port, "
             "no browser. Every flag below applies in either mode; --host, "
             "--port and --reload are the server's own",
    )
    parser.add_argument(
        "--steps", type=int, default=2000, metavar="N",
        help="give up after N pump iterations when --headless (default 2000); "
             "a run that settles on its own stops well before this",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--scenario", "-s", default=default,
        choices=options, metavar="ID",
        help=f"scenario to load on startup (default: {default})",
    )
    parser.add_argument(
        "--world", action="store_true",
        help="run commands against the simulated world model; without it "
             "they dispatch to stand-ins that actuate nothing",
    )
    parser.add_argument(
        "--parts", type=int, default=None,
        help="override source token count (used with --world)",
    )
    parser.add_argument(
        "--machine-duration", type=float, default=None,
        help="seconds for a machine.run device command, so machining is "
             "visible in the UI (used with --world; default ~instant)",
    )
    parser.add_argument(
        "--arm-duration", type=float, default=None,
        help="seconds for an arm moveJ/moveL device command, so the pick "
             "chain reads as visible steps (used with --world; default 0.3)",
    )
    parser.add_argument(
        "--gripper-duration", type=float, default=None,
        help="seconds for a gripper grasp device command, so the pick chain "
             "reads as visible steps (used with --world; default 0.3)",
    )
    parser.add_argument(
        "--no-goals", action="store_true",
        help="lift every @goal gate: the decision table is still consulted, "
             "but no transition is blocked by it (equivalent to clicking the "
             "goal label in the UI)",
    )
    parser.add_argument(
        "--workflow", default=None, choices=sorted(list_workflows()), metavar="NAME",
        help="hold back every move that would leave the workflow's safe set — "
             "pump and operator alike; applies while the workflow's own net "
             "runs (see python -m petri.safety NAME)",
    )
    parser.add_argument(
        "--list", action="store_true",
        help="print available scenarios and exit",
    )
    parser.add_argument("--reload", action="store_true", help="dev autoreload")
    args = parser.parse_args()

    if args.list:
        for sid in options:
            print(f"{sid:<18} {descriptions[sid]}")
        sys.exit(0)

    # Device durations exist so a command reads as a visible step in the UI.
    # Headless has nobody watching, so an unset duration means instant there
    # — an explicit --arm-duration still wins, for testing the slow path.
    idle = 0.0 if args.headless else None
    durations = [
        idle if d is None else d
        for d in (args.machine_duration, args.arm_duration, args.gripper_duration)
    ]

    phase_driver_factory = None
    if args.world:
        phase_driver_factory = lambda sid: _build_world_phase_driver(
            sid, args.parts, *durations,
        )
        if phase_driver_factory(args.scenario) is None:
            print(
                f"  note: scenario {args.scenario!r} has no world: block — "
                f"ignoring --world (dispatching to stand-ins)"
            )

    if args.headless:
        sys.exit(_run_headless(args, scenarios, phase_driver_factory))

    import uvicorn
    from .server import create_app

    app = create_app(
        scenario=args.scenario,
        phase_driver_factory=phase_driver_factory,
        goal_override=args.no_goals,
        parts=args.parts,
        workflow=args.workflow,
    )
    print(f"\n  petri ready → http://{args.host}:{args.port}  (scenario: {args.scenario})\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


def _run_headless(args, scenarios, phase_driver_factory) -> int:
    """Drive one Session to idle on stdout. Exit 1 if the pump crashed."""
    from . import headless

    session = Session(
        SessionConfig(scenarios=scenarios, initial_scenario=args.scenario),
        goal_override=args.no_goals,
        parts=args.parts,
        phase_driver_factory=phase_driver_factory,
        stand_in_duration=0.0,
        workflow=args.workflow,
    )
    print(f"\n  {args.scenario} · phases from {session.phase_driver.source_name}\n")
    asyncio.run(headless.run(session, max_steps=args.steps))
    headless.summarise(session)
    return 1 if session.pump_error else 0


if __name__ == "__main__":
    main()

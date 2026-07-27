from __future__ import annotations

from pathlib import Path
from typing import Generator

import clips

from world import (
    World, CNC, Vise, Part, PartState, ArmPos,
    step, MoveTo, PickPart, PlacePart, PickSource, PlaceOutput,
    PickVise, PlaceVise, Process,
)

RULES_FILE = Path(__file__).parent / "clips_rules.clp"

_ARM_POS_MAP = {
    "STATION": ArmPos.STATION,
    "CNC": ArmPos.CNC,
    "SOURCE": ArmPos.SOURCE,
    "OUTPUT": ArmPos.OUTPUT,
}


def _nil_id(obj):
    return "nil" if obj is None else obj.id

def _part_str(p):
    return "nil" if p is None else f"{p.id}:{p.state.name}"


def _armpos_str(p):
    return p.name


def _assert_world(env, w: World):
    env.assert_string(
        f'(arm (position {_armpos_str(w.arm.position)})'
        f' (state {"MOVING" if w.arm.state.name == "MOVING" else "IDLE"})'
        f' (fork {_nil_id(w.arm.fork)})'
        f' (g1 {_nil_id(w.arm.gripper1)})'
        f' (g2 {_nil_id(w.arm.gripper2)}))'
    )
    env.assert_string(
        f'(station (vise {_nil_id(w.station)})'
        f' (part {_nil_id(w.station.part if w.station else None)}))'
    )
    env.assert_string(
        f'(cnc (bay1 {_nil_id(w.cnc.bay1)})'
        f' (bay2 {_nil_id(w.cnc.bay2)}))'
    )
    for vise in (w.cnc.bay1, w.cnc.bay2, w.station):
        if vise is not None:
            env.assert_string(
                f'(vise (id {vise.id}) (part {_nil_id(vise.part)}))'
            )
    for part in w.source:
        env.assert_string(f'(part (id {part.id}) (state {part.state.name}))')
    for part in w.output:
        env.assert_string(f'(part (id {part.id}) (state {part.state.name}))')
    for gr in (w.arm.gripper1, w.arm.gripper2):
        if gr is not None:
            env.assert_string(f'(part (id {gr.id}) (state {gr.state.name}))')
    for part in _parts_in_vises(w):
        if part is not None:
            env.assert_string(f'(part (id {part.id}) (state {part.state.name}))')
    env.assert_string(f'(source (count {len(w.source)}))')
    env.assert_string(f'(output (count {len(w.output)}))')


def _parts_in_vises(w: World):
    for v in (w.cnc.bay1, w.cnc.bay2, w.station):
        if v is not None and v.part is not None:
            yield v.part


def _find_do_fact(env):
    for f in env.facts():
        if f.template is not None and f.template.name == "do":
            return f
    return None


def _resolve_arg(a):
    if a is None or a == "nil":
        return None
    if a == "ONE":
        return 1
    if a == "TWO":
        return 2
    if isinstance(a, str) and a in _ARM_POS_MAP:
        return _ARM_POS_MAP[a]
    return a


def _parse_action(do_fact):
    action = str(do_fact["action"])
    raw = do_fact["arg1"]
    arg1 = str(raw) if raw != "nil" else None

    a1 = _resolve_arg(arg1)

    def _make_pick_vise():
        if action == "pick_vise" and arg1 is not None and arg1 != "nil":
            return PickVise(id=arg1)
        return PickVise()

    M = {
        "move_to": MoveTo,
        "pick_source": PickSource,
        "pick_part": PickPart,
        "place_part": PlacePart,
        "place_output": PlaceOutput,
        "pick_vise": _make_pick_vise,
        "place_vise": lambda: PlaceVise(),
        "process": lambda: Process(),
    }
    fn = M.get(action)
    if fn is None:
        raise ValueError(f"unknown action: {action}")
    return fn(a1) if action in ("move_to", "pick_source", "pick_part", "place_part", "place_output") else fn()


def _collect_goals(env):
    goals = []
    for f in env.facts():
        if f.template is not None and f.template.name == "goal":
            goals.append(dict(f))
    return goals


def _assert_goals(env, goals):
    for g in goals:
        env.assert_string(
            f'(goal (task {g["task"]}) (vise {g["vise"]}) (part {g["part"]}))'
        )


def clips_cycle(env, w: World, max_steps: int = 200) -> Generator[tuple, None, None]:
    goals = []
    for _ in range(max_steps):
        env.reset()
        _assert_world(env, w)
        _assert_goals(env, goals)
        env.run()
        do_fact = _find_do_fact(env)
        if do_fact is None:
            return
        goals = _collect_goals(env)
        task = goals[0]["task"] if goals else ""
        action = _parse_action(do_fact)
        do_fact.retract()
        step(w, action)
        yield action, w, task


def _vise_status(w, vid: str):
    for v in (w.station, w.cnc.bay1, w.cnc.bay2):
        if v is not None and v.id == vid:
            loc = "sta" if v is w.station else "cnc"
            if v.part is None:
                return loc
            return f"{loc} {_part_str(v.part)}"
    if w.arm.fork is not None and w.arm.fork.id == vid:
        if w.arm.fork.part is None:
            return "arm"
        return f"arm {_part_str(w.arm.fork.part)}"
    return "nil"


def run_demo(num_parts: int = 2, trace: bool = True):
    vises = [Vise("vA"), Vise("vB")]
    raw_parts = [Part(f"p{i+1}") for i in range(num_parts)]
    w = World(cnc=CNC(bay1=vises[0], bay2=vises[1]), source=raw_parts)

    env = clips.Environment()
    env.load(str(RULES_FILE))

    H = ("  {:>4s}  {:<22s}  {:<12s}  {:<8s}  {:<4s}  {:<10s}  {:<10s}"
         "  {:<14s}  {:<14s}  {:>3s}  {:>3s}")
    if trace:
        print(H.format("step", "action", "task", "arm_pos", "fork",
                       "g1", "g2", "vA", "vB", "src", "out"))
        print(H.format("----", "------", "----", "--------", "----",
                       "----------", "----------", "--------------", "--------------", "---", "---"))
        print()

    def status_str(w, i):
        a = w.arm
        return H.format(str(i), "", "",
                        a.position.name, _nil_id(a.fork),
                        _part_str(a.gripper1), _part_str(a.gripper2),
                        _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                        str(len(w.source)), str(len(w.output)))

    if trace:
        print(status_str(w, 0))

    for i, (action, w, task) in enumerate(clips_cycle(env, w), 1):
        if trace:
            name = type(action).__name__
            detail = ""
            if isinstance(action, (PickSource, PickPart, PlacePart, PlaceOutput)):
                detail = f"(g{action.gripper})"
            elif isinstance(action, MoveTo):
                detail = f"({action.target.name})"
            label = f"{name}{detail}"
            print(H.format(str(i), label, task,
                          w.arm.position.name, _nil_id(w.arm.fork),
                          _part_str(w.arm.gripper1), _part_str(w.arm.gripper2),
                          _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                          str(len(w.source)), str(len(w.output))))

    if trace:
        print(f"\nDone — {len(w.output)} part(s) in output")

    return w


def _collect_phase(env):
    for f in env.facts():
        if f.template is not None and f.template.name == "phase":
            return f["name"]
    return None


def simple_cycle(env, w: World, max_steps: int = 200) -> Generator[tuple, None, None]:
    phase = "FETCH_VISE"
    stuck = 0
    for _ in range(max_steps):
        env.reset()
        _assert_world(env, w)
        if phase is not None and phase != "DONE":
            env.assert_string(f'(phase (name {phase}))')
        env.run()
        do_fact = _find_do_fact(env)
        if do_fact is not None:
            stuck = 0
            phase = _collect_phase(env)
            action = _parse_action(do_fact)
            do_fact.retract()
            step(w, action)
            yield action, w, (phase or "")
        else:
            new_phase = _collect_phase(env)
            if new_phase == phase:
                stuck += 1
                if stuck > 5:
                    return
            else:
                stuck = 0
                phase = new_phase


def run_simple_demo(num_parts: int = 2, trace: bool = True):
    vises = [Vise("vA"), Vise("vB")]
    raw_parts = [Part(f"p{i+1}") for i in range(num_parts)]
    w = World(cnc=CNC(bay1=vises[0], bay2=vises[1]), source=raw_parts)

    rules_file = Path(__file__).parent / "simple_rules.clp"
    env = clips.Environment()
    env.load(str(rules_file))

    H = ("  {:>4s}  {:<22s}  {:<14s}  {:<8s}  {:<4s}  {:<10s}  {:<10s}"
         "  {:<14s}  {:<14s}  {:>3s}  {:>3s}")
    if trace:
        print(H.format("step", "action", "phase", "arm_pos", "fork",
                       "g1", "g2", "vA", "vB", "src", "out"))
        print(H.format("----", "------", "-----", "--------", "----",
                       "----------", "----------", "--------------", "--------------", "---", "---"))
        print()

    def status_str(w, i):
        a = w.arm
        return H.format(str(i), "", "",
                        a.position.name, _nil_id(a.fork),
                        _part_str(a.gripper1), _part_str(a.gripper2),
                        _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                        str(len(w.source)), str(len(w.output)))

    if trace:
        print(status_str(w, 0))

    for i, (action, w, phase) in enumerate(simple_cycle(env, w), 1):
        if trace:
            name = type(action).__name__
            detail = ""
            if isinstance(action, (PickSource, PickPart, PlacePart, PlaceOutput)):
                detail = f"(g{action.gripper})"
            elif isinstance(action, MoveTo):
                detail = f"({action.target.name})"
            label = f"{name}{detail}"
            print(H.format(str(i), label, phase,
                          w.arm.position.name, _nil_id(w.arm.fork),
                          _part_str(w.arm.gripper1), _part_str(w.arm.gripper2),
                          _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                          str(len(w.source)), str(len(w.output))))

    if trace:
        print(f"\nDone — {len(w.output)} part(s) in output")

    return w


if __name__ == "__main__":
    run_demo(2)

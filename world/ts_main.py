from __future__ import annotations

from pathlib import Path
import sys

import clips

from world import World, CNC, Vise, Part
from world.executor import execute, FetchVise, LoadRaw, Shuttle, ReturnVise, Extract, LoadSemi, Output, Process

RULES_FILE = Path(__file__).parent / "ts.clp"

ACTION_MAP = {
    "fetch_vise": lambda a: FetchVise(vise_id=a) if a else None,
    "load_raw": lambda a: LoadRaw(),
    "shuttle": lambda a: Shuttle(),
    "process": lambda a: Process(),
    "extract": lambda a: Extract(),
    "load_semi": lambda a: LoadSemi(),
    "output": lambda a: Output(),
    "return_vise": lambda a: ReturnVise(),
}

COMPOUND_LABELS = {
    FetchVise: "FetchVise",
    LoadRaw: "LoadRaw",
    Shuttle: "Shuttle",
    ReturnVise: "ReturnVise",
    Extract: "Extract",
    LoadSemi: "LoadSemi",
    Output: "Output",
    Process: "Process",
}


def _nil_id(obj):
    return "nil" if obj is None else obj.id


def _part_str(p):
    return "nil" if p is None else f"{p.id}:{p.state.name}"


def _vise_status(w, vid):
    for v in (w.station, w.cnc.bay1, w.cnc.bay2):
        if v is not None and v.id == vid:
            loc = "sta" if v is w.station else "cnc"
            return loc if v.part is None else f"{loc} {_part_str(v.part)}"
    return "nil"


def _assert_world(env, w):
    env.assert_string(
        f'(arm (state {"MOVING" if w.arm.state.name == "MOVING" else "IDLE"})'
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
            env.assert_string(f'(vise (id {vise.id}) (part {_nil_id(vise.part)}))')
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


def _parts_in_vises(w):
    for v in (w.cnc.bay1, w.cnc.bay2, w.station):
        if v is not None and v.part is not None:
            yield v.part


def _find_do_fact(env):
    for f in env.facts():
        if f.template is not None and f.template.name == "do":
            return f
    return None


def _parse_compound(do_fact):
    action = str(do_fact["action"])
    raw = do_fact["arg1"]
    arg1 = str(raw) if raw != "nil" else None
    maker = ACTION_MAP.get(action)
    if maker is None:
        raise ValueError(f"unknown action: {action}")
    return maker(arg1)


def cycle(env, w, max_steps=200):
    for _ in range(max_steps):
        env.reset()
        _assert_world(env, w)
        env.run()
        do_fact = _find_do_fact(env)
        if do_fact is None:
            return
        compound = _parse_compound(do_fact)
        do_fact.retract()
        yield compound, w


def main():
    num_parts = 1
    max_steps = 200
    trace = True
    substeps = False
    for a in sys.argv[1:]:
        if a == "--no-trace":
            trace = False
        elif a == "--substeps":
            substeps = True
        elif a.startswith("--max-steps="):
            max_steps = int(a.split("=")[1])
        elif a.startswith("--parts="):
            num_parts = int(a.split("=")[1])
        elif not a.startswith("--"):
            num_parts = int(a)

    vises = [Vise("vA"), Vise("vB")]
    raw = [Part(f"p{i+1}") for i in range(num_parts)]
    w = World(cnc=CNC(bay1=vises[0], bay2=vises[1]), source=raw)

    env = clips.Environment()
    env.load(str(RULES_FILE))

    H = "  {:>4s}  {:<22s}  {:>7s}  {:>5s}  {:>10s}  {:>10s}  {:>14s}  {:>14s}  {:>3s}  {:>3s}"
    if trace:
        print(H.format("step", "action", "pos", "fork", "g1", "g2", "vA", "vB", "src", "out"))
        print(H.format("----", "------", "---", "----", "----------", "----------", "--------------", "--------------", "---", "---"))
        print(H.format("0", "", w.arm.position.name, _nil_id(w.arm.fork),
                       _part_str(w.arm.gripper1), _part_str(w.arm.gripper2),
                       _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                       str(len(w.source)), str(len(w.output))))

    step_num = 0
    for compound, w in cycle(env, w, max_steps):
        if substeps:
            for name, w in execute(w, compound):
                step_num += 1
                if trace:
                    print(H.format(str(step_num), name,
                                   w.arm.position.name, _nil_id(w.arm.fork),
                                   _part_str(w.arm.gripper1), _part_str(w.arm.gripper2),
                                   _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                                   str(len(w.source)), str(len(w.output))))
        else:
            for _, w in execute(w, compound):
                pass
            step_num += 1
            if trace:
                if isinstance(compound, FetchVise):
                    label = f"FetchVise({compound.vise_id})"
                else:
                    label = COMPOUND_LABELS.get(type(compound), type(compound).__name__)
                print(H.format(str(step_num), label,
                               w.arm.position.name, _nil_id(w.arm.fork),
                               _part_str(w.arm.gripper1), _part_str(w.arm.gripper2),
                               _vise_status(w, 'vA'), _vise_status(w, 'vB'),
                               str(len(w.source)), str(len(w.output))))

    if trace:
        print(f"\nDone — {len(w.output)} part(s) in output")


if __name__ == "__main__":
    main()

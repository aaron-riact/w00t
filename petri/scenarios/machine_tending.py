"""Machine-tending cell: robot loads parts into 2 CNCs, then washer, then output.

Resources:
    robot_free      1 robot, acquired briefly for pick/load/unload
    cnc_free        2 CNCs (CNC_A, CNC_B), held during machining
    washer_free     1 washer, the natural bottleneck

Flow (cyclic at the end so parts keep coming):
    raw → pick → robot_holding_in → load → in_cnc → machine → cnc_done
        → unload → robot_holding_out → wash_load → in_washer → wash
        → washed → place → output
"""
from __future__ import annotations

from typing import List, Tuple

from ..builder import Flow, ResourcePool
from ..net import Phase, PetriNet
from ..tokens import ResourceToken, Token


NAME = "Machine Tending Cell"
DESCRIPTION = (
    "A small robotic cell with one robot, two CNCs and one washer. "
    "Watch the washer become the bottleneck and parallelism emerge across CNCs."
)


def build() -> PetriNet:
    f = Flow("machine_tending")

    # ---- places (laid out left → right) ------------------------------ #
    raw          = f.place("raw",                 label="raw stock",    x= 80,  y=240)
    held_in      = f.place("robot_holding_in",    label="robot holds (in)",   x=240, y=120)
    in_cnc       = f.place("in_cnc",              label="in CNC",       x=420, y=120)
    cnc_done     = f.place("cnc_done",            label="CNC done",     x=600, y=120)
    held_out     = f.place("robot_holding_out",   label="robot holds (out)",  x=760, y=240)
    in_washer    = f.place("in_washer",           label="in washer",    x=920, y=240)
    washed       = f.place("washed",              label="washed",       x=1080, y=240)
    output       = f.place("output",              label="output bin",   x=1240, y=240)

    # resource pools (drawn below the main flow)
    robot_free   = f.place("robot_free",   label="robot free",  x=240, y=420)
    cnc_free     = f.place("cnc_free",     label="CNC free",    x=420, y=420)
    washer_free  = f.place("washer_free",  label="washer free", x=920, y=420)

    # ---- transitions ------------------------------------------------- #
    pick = f.transition(
        "pick", label="pick",
        x=160, y=240,
        phases=[Phase("approach", 1), Phase("grasp", 1), Phase("retreat", 1)],
        output_builder=_pick_outputs,
    )
    load = f.transition(
        "load", label="load CNC",
        x=320, y=120,
        phases=[Phase("approach", 1), Phase("place", 1), Phase("retreat", 1)],
        output_builder=_load_outputs,
    )
    machine = f.transition(
        "machine", label="machine",
        x=500, y=120,
        phases=[Phase("rough", 2), Phase("finish", 2)],
        output_builder=_machine_outputs,
    )
    unload = f.transition(
        "unload", label="unload",
        x=680, y=180,
        phases=[Phase("approach", 1), Phase("grasp", 1), Phase("retreat", 1)],
        output_builder=_unload_outputs,
    )
    wash_load = f.transition(
        "wash_load", label="load washer",
        x=840, y=240,
        phases=[Phase("place", 1)],
        output_builder=_wash_load_outputs,
    )
    wash = f.transition(
        "wash", label="wash",
        x=1000, y=240,
        phases=[Phase("soak", 2), Phase("rinse", 1)],
        output_builder=_wash_outputs,
    )
    place_out = f.transition(
        "place_out", label="place out",
        x=1160, y=240,
    )

    # ---- arcs -------------------------------------------------------- #
    f.connect(raw, pick); f.connect(robot_free, pick); f.connect(pick, held_in)
    f.connect(held_in, load); f.connect(robot_free, load); f.connect(cnc_free, load)
    f.connect(load, in_cnc)
    f.connect(in_cnc, machine); f.connect(machine, cnc_done)
    f.connect(cnc_done, unload); f.connect(robot_free, unload); f.connect(unload, held_out)
    f.connect(held_out, wash_load); f.connect(washer_free, wash_load)
    f.connect(wash_load, in_washer)
    f.connect(in_washer, wash); f.connect(wash, washed)
    f.connect(washed, place_out); f.connect(place_out, output)

    # ---- initial marking -------------------------------------------- #
    ResourcePool(robot_free, "robot").create(["R1"])
    ResourcePool(cnc_free, "cnc").create(["CNC_A", "CNC_B"])
    ResourcePool(washer_free, "washer").create(["W1"])
    for i in range(5):
        raw.add(Token(kind="part", data={"label": f"P{i+1}", "process": "OP10"}))

    return f.build()


# --------------------------------------------------------------------------- #
# Output builders. These encode the resource-release rules from the design    #
# discussion (robot released after each touch; CNC stays busy through         #
# machining; washer stays busy through wash).                                  #
# --------------------------------------------------------------------------- #

def _split(consumed):
    """Return (part, resources_by_type)."""
    part = None
    resources = {}
    for tok in consumed:
        if isinstance(tok, ResourceToken):
            resources.setdefault(tok.resource_type, []).append(tok)
        else:
            part = tok
    return part, resources


def _pick_outputs(consumed, inst) -> List[Tuple[str, Token]]:
    part, res = _split(consumed)
    return [
        ("robot_holding_in", part),
        ("robot_free", res["robot"][0]),
    ]


def _load_outputs(consumed, inst) -> List[Tuple[str, Token]]:
    part, res = _split(consumed)
    # Tag the part so unload deposits the right resource id.
    part.data["cnc"] = res["cnc"][0].resource_id
    return [
        ("in_cnc", part),
        ("robot_free", res["robot"][0]),
        # CNC token rides with the part — represented by tagging part.data["cnc"];
        # we keep CNC OUT of the free pool by NOT recycling it here.
    ]


def _machine_outputs(consumed, inst) -> List[Tuple[str, Token]]:
    # The CNC token isn't consumed by `machine` (it isn't an input); the CNC
    # stays "busy" simply because we never released it after `load`. Here the
    # part advances to cnc_done.
    part, _ = _split(consumed)
    return [("cnc_done", part)]


def _unload_outputs(consumed, inst) -> List[Tuple[str, Token]]:
    part, res = _split(consumed)
    cnc_id = part.data.pop("cnc", None)
    out: List[Tuple[str, Token]] = [
        ("robot_holding_out", part),
        ("robot_free", res["robot"][0]),
    ]
    if cnc_id is not None:
        out.append(("cnc_free", ResourceToken(resource_type="cnc", resource_id=cnc_id)))
    return out


def _wash_load_outputs(consumed, inst) -> List[Tuple[str, Token]]:
    part, res = _split(consumed)
    part.data["washer"] = res["washer"][0].resource_id
    return [("in_washer", part)]


def _wash_outputs(consumed, inst) -> List[Tuple[str, Token]]:
    part, _ = _split(consumed)
    washer_id = part.data.pop("washer", None)
    out: List[Tuple[str, Token]] = [("washed", part)]
    if washer_id is not None:
        out.append(("washer_free", ResourceToken(resource_type="washer", resource_id=washer_id)))
    return out

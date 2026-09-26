"""The handover subnet: one template holds the physics of both handover
styles; which a cell may use is a rule."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from petri.rhythm import Rhythm
from petri.safety import SafeSet
from petri.scenarios import SCENARIO_DIR, load_scenario

# One gripper on one arm, one vise, one machining step; the handover
# between gripper and vise is the shipped template.
VISE_CELL = """
name: vise_cell
places:
  source:       {}
  in_gripper:   {}
  gripper_free: {resource_pool: gripper}
  arm:          {resource_pool: robot}
  vise_open:    {}
  vise_closed:  {}
  in_vise:      {capacity: 1}
  output:       {}
transitions:
  pick:
    consume: [{place: source, bind: part}, {place: gripper_free, bind: gripper},
              {place: arm, bind: arm}]
    produce: [{place: in_gripper, pack: [gripper, part]}, {place: arm, ref: arm, is_return: true}]
  put:
    condition: "$part.state=done"
    consume: [{place: in_gripper, bind: h, unpack: [gripper, part]}, {place: arm, bind: arm}]
    produce: [{place: output, ref: part}, {place: gripper_free, ref: gripper, is_return: true},
              {place: arm, ref: arm, is_return: true}]
  clamp:
    consume: [{place: vise_open, bind: v}]
    produce: [{place: vise_closed, ref: v}]
  unclamp:
    consume: [{place: vise_closed, bind: v}]
    produce: [{place: vise_open, ref: v}]
  machine:
    condition: "$part.state=raw"
    consume: [{place: in_vise, bind: part}, {place: vise_closed, bind: v}]
    produce: [{place: in_vise, ref: part, state: {raw: done}},
              {place: vise_closed, ref: v, is_return: true}]
use:
  vise:
    subnet: handover
    ports: {in_gripper: in_gripper, gripper_free: gripper_free, arm: arm,
            holder_open: vise_open, in_holder: in_vise}
marking:
  source:       [{label: P1, state: raw}]
  gripper_free: [{resource: gripper, id: G1}]
  arm:          [{resource: robot, id: R1}]
  vise_open:    [{resource: vise, id: V}]
"""
NEVER_LOOSE = "in_vise, vise_open"          # a part in the vise with the vise open


@pytest.fixture(scope="module")
def cell(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("cells")
    (root / "subnets").mkdir()
    shutil.copy(SCENARIO_DIR / "subnets" / "handover.yaml", root / "subnets")
    (root / "vise_cell.yaml").write_text(VISE_CELL)
    return root / "vise_cell.yaml"


def _loose(key) -> bool:
    places = dict(key)
    return bool(places.get("in_vise")) and bool(places.get("vise_open"))


def test_the_template_expands_into_four_gripper_moves(cell) -> None:
    net = load_scenario(cell)
    assert {"vise.insert", "vise.release", "vise.grip", "vise.withdraw"} <= set(net.transitions)
    assert "vise.both" in net.places
    assert net.groups["vise"].children


def test_the_physics_allows_both_handover_styles(cell) -> None:
    """Without a rule the part can be left loose — released into the open
    vise before it clamps, or unclamped before it is gripped."""
    safe = SafeSet(cell, deliver=["output"])
    assert any(_loose(k) for k in safe.moves)


def test_never_loose_leaves_only_both_closed(cell) -> None:
    safe = SafeSet(cell, never=[NEVER_LOOSE], deliver=["output"])
    assert safe.start in safe.safe
    assert not any(_loose(k) for k in safe.safe)
    blocked = safe.blocked()
    rule = f"breaks never {NEVER_LOOSE}"
    assert ("vise.release", rule) in blocked     # releasing into the open vise
    assert ("unclamp", rule) in blocked          # unclamping an ungripped part


def test_the_plan_loads_and_unloads_both_closed(cell) -> None:
    """With the rule, the one part goes in gripped-then-clamped-then-released,
    and comes out gripped-then-unclamped-then-withdrawn."""
    rhythm = Rhythm(SafeSet(cell, never=[NEVER_LOOSE], deliver=["output"], durations={}))
    moves = [step[0][0] for _, step in rhythm.batch(1) if step[0]]
    assert moves == ["pick", "vise.insert", "clamp", "vise.release", "machine",
                     "vise.grip", "unclamp", "vise.withdraw", "put"]


def test_gripped_and_held_is_a_state_of_its_own(cell) -> None:
    """Between inserting and releasing, the part is in neither the gripper
    nor the vise alone: it is in `both`, and the vise can clamp on it."""
    from petri.engine import PetriEngine

    net = load_scenario(cell)
    engine = PetriEngine(net)
    for tid in ("pick", "vise.insert"):
        engine.fire(tid)
        while engine.instances:
            engine.tick()
    assert net.places["vise.both"].tokens and not net.places["in_vise"].tokens
    assert "clamp" in {t.id for t, _ in engine.enabled_transitions()}

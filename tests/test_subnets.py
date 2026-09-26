"""Subnet templates: expanded at load into an ordinary flat net."""
from __future__ import annotations

from pathlib import Path

import pytest

from petri.engine import PetriEngine
from petri.safety import SafeSet
from petri.scenarios import ScenarioLoadError, _rename_places, list_scenarios, load_scenario
from petri.scheduler import RoundRobin

# A transfer: take a part from src into a one-slot buffer, then give it to
# dst. A gate token, marked by the template itself, lets one part through
# at a time.
TRANSFER = """
description: Move a part from src to dst through a one-slot buffer.
ports: [src, dst]
places:
  buffer: {label: "in transit", x: 0, y: 0, capacity: 1}
  gate:   {label: "gate",       x: 0, y: 80}
transitions:
  take:
    x: -60
    y: 0
    condition: "!buffer"
    consume: [{place: src, bind: p}, {place: gate, bind: g}]
    produce: [{place: buffer, ref: p}, {place: gate, ref: g, is_return: true}]
    phases: [{name: take, duration: 2}]
  give:
    x: 60
    y: 0
    consume: [{place: buffer, bind: p}]
    produce: [{place: dst, ref: p}]
marking:
  gate: [{label: G}]
"""

USES_IT_TWICE = """
name: line
places:
  source: {x: 0,   y: 0}
  middle: {x: 200, y: 0, capacity: 2}
  output: {x: 400, y: 0}
use:
  first:  {subnet: transfer, ports: {src: source, dst: middle}, x: 100, y: 100, label: "first leg"}
  second: {subnet: transfer, ports: {src: middle, dst: output}, x: 300, y: 100}
marking:
  source: [{label: P1}, {label: P2}, {label: P3}]
"""

# The same net, written out by hand: what expansion must produce.
BY_HAND = """
name: line
places:
  source:        {x: 0,   y: 0}
  middle:        {x: 200, y: 0, capacity: 2}
  output:        {x: 400, y: 0}
  first.buffer:  {label: "in transit (first)", x: 100, y: 100, capacity: 1}
  first.gate:    {label: "gate (first)",       x: 100, y: 180}
  second.buffer: {label: "in transit (second)", x: 300, y: 100, capacity: 1}
  second.gate:   {label: "gate (second)",       x: 300, y: 180}
transitions:
  first.take:
    label: "take (first)"
    x: 40
    y: 100
    condition: "!first.buffer"
    consume: [{place: source, bind: p}, {place: first.gate, bind: g}]
    produce: [{place: first.buffer, ref: p}, {place: first.gate, ref: g, is_return: true}]
    phases: [{name: take, duration: 2}]
  first.give:
    label: "give (first)"
    x: 160
    y: 100
    consume: [{place: first.buffer, bind: p}]
    produce: [{place: middle, ref: p}]
  second.take:
    label: "take (second)"
    x: 240
    y: 100
    condition: "!second.buffer"
    consume: [{place: middle, bind: p}, {place: second.gate, bind: g}]
    produce: [{place: second.buffer, ref: p}, {place: second.gate, ref: g, is_return: true}]
    phases: [{name: take, duration: 2}]
  second.give:
    label: "give (second)"
    x: 360
    y: 100
    consume: [{place: second.buffer, bind: p}]
    produce: [{place: output, ref: p}]
groups:
  first:  {label: "first leg", subnet: transfer,
           children: [first.buffer, first.gate, first.take, first.give]}
  second: {label: "second",    subnet: transfer,
           children: [second.buffer, second.gate, second.take, second.give]}
marking:
  source: [{label: P1}, {label: P2}, {label: P3}]
  first.gate: [{label: G}]
  second.gate: [{label: G}]
"""


@pytest.fixture()
def scenarios(tmp_path) -> Path:
    (tmp_path / "subnets").mkdir()
    (tmp_path / "subnets" / "transfer.yaml").write_text(TRANSFER)
    (tmp_path / "line.yaml").write_text(USES_IT_TWICE)
    (tmp_path / "by_hand.yaml").write_text(BY_HAND)
    return tmp_path


def _without_ids(x):
    """to_dict() with token ids dropped — they are fresh on every load."""
    if isinstance(x, dict):
        return {k: _without_ids(v) for k, v in x.items() if k != "id" or "kind" not in x}
    if isinstance(x, list):
        return [_without_ids(v) for v in x]
    return x


def test_an_expanded_net_is_the_net_written_by_hand(scenarios) -> None:
    expanded = load_scenario(scenarios / "line.yaml").to_dict()
    by_hand = load_scenario(scenarios / "by_hand.yaml").to_dict()
    assert _without_ids(expanded) == _without_ids(by_hand)


def test_an_instance_group_names_its_subnet(scenarios) -> None:
    """So the UI can draw it closed, as one box."""
    groups = {g["id"]: g for g in load_scenario(scenarios / "line.yaml").to_dict()["groups"]}
    assert groups["first"]["subnet"] == "transfer"
    plain = load_scenario(list_scenarios()["machine_tending"]).to_dict()["groups"]
    assert plain and all("subnet" not in g for g in plain)   # a hand-drawn group stays open


def test_every_node_says_which_instance_it_belongs_to(scenarios) -> None:
    """Both legs' buffers are "in transit"; in a list of moves or places,
    only the instance tells them apart."""
    net = load_scenario(scenarios / "line.yaml")
    assert net.places["first.buffer"].label == "in transit (first)"
    assert net.places["second.buffer"].label == "in transit (second)"
    assert net.transitions["first.take"].label == "take (first)"    # unlabelled: its id


def test_and_it_runs_the_same(scenarios) -> None:
    def run(path):
        engine = PetriEngine(load_scenario(path), history=False)
        scheduler, fired = RoundRobin(), []
        for _ in range(30):
            choice = scheduler.choose(engine.enabled_transitions())
            if choice:
                fired.append(choice[0].id)
                engine.fire(choice[0].id, [t.id for t in choice[1]])
            engine.tick()
        return fired, sorted(t.data["label"] for t in engine.net.places["output"].tokens)
    assert run(scenarios / "line.yaml") == run(scenarios / "by_hand.yaml")
    assert run(scenarios / "line.yaml")[1] == ["P1", "P2", "P3"]


def test_and_the_analysis_sees_the_same_net(scenarios) -> None:
    assert (SafeSet(scenarios / "line.yaml").report()
            == SafeSet(scenarios / "by_hand.yaml").report())


def test_conditions_name_the_parents_places() -> None:
    names = {"buffer": "feed.buffer", "src": "source"}
    renamed = _rename_places("!buffer, ?src.part=P1 | ?!src.vise.state=raw, buffer",
                             names.__getitem__)
    assert renamed == "!feed.buffer, ?source.part=P1 | ?!source.vise.state=raw, feed.buffer"
    # Bindings and goals are not places.
    assert _rename_places("?part, $part.state=raw, @goal FEED", names.__getitem__) == (
        "?part, $part.state=raw, @goal FEED")


@pytest.mark.parametrize("use, message", [
    ("{subnet: transfer, ports: {src: source}}", r"missing \['dst'\]"),
    ("{subnet: transfer, ports: {src: source, dst: output, via: middle}}", r"unknown \['via'\]"),
    ("{subnet: conveyor, ports: {}}", "no subnet 'conveyor'"),
    ("{ports: {src: source, dst: output}}", "needs a subnet"),
])
def test_a_misused_subnet_is_refused_at_load(scenarios, use, message) -> None:
    path = scenarios / "bad.yaml"
    path.write_text("places: {source: {}, middle: {}, output: {}}\n"
                    f"use:\n  feed: {use}\n")
    with pytest.raises(ScenarioLoadError, match=message):
        load_scenario(path)


def test_a_template_cannot_reach_into_its_parent(scenarios) -> None:
    (scenarios / "subnets" / "leaky.yaml").write_text(
        "ports: [src]\n"
        "transitions:\n"
        "  t: {consume: [{place: src, bind: p}], produce: [{place: output, ref: p}]}\n")
    path = scenarios / "leak.yaml"
    path.write_text("places: {source: {}, output: {}}\n"
                    "use:\n  feed: {subnet: leaky, ports: {src: source}}\n")
    with pytest.raises(ScenarioLoadError, match="names 'output', which is neither a port"):
        load_scenario(path)


def test_an_instance_cannot_overwrite_what_is_there(scenarios) -> None:
    path = scenarios / "clash.yaml"
    path.write_text("places: {source: {}, output: {}, feed.buffer: {}}\n"
                    "use:\n  feed: {subnet: transfer, ports: {src: source, dst: output}}\n")
    with pytest.raises(ScenarioLoadError, match="'feed.buffer' is already in the net"):
        load_scenario(path)


def test_a_template_has_only_the_keys_a_template_has(scenarios) -> None:
    (scenarios / "subnets" / "odd.yaml").write_text("ports: []\nmerges: {}\n")
    path = scenarios / "odd_use.yaml"
    path.write_text("places: {}\nuse:\n  x: {subnet: odd, ports: {}}\n")
    with pytest.raises(ScenarioLoadError, match=r"unknown keys \['merges'\]"):
        load_scenario(path)


def test_an_unbounded_place_stops_the_analysis_with_its_name(scenarios) -> None:
    """The first leg can pile parts into an unbounded middle place faster
    than the second takes them; with endless supply the state space never
    ends. The analysis used to search forever; now it stops and says where."""
    text = (scenarios / "line.yaml").read_text().replace(
        "middle: {x: 200, y: 0, capacity: 2}", "middle: {x: 200, y: 0}")
    (scenarios / "unbounded.yaml").write_text(text)
    with pytest.raises(ValueError, match="'middle' reached .* tokens. Give it a capacity"):
        SafeSet(scenarios / "unbounded.yaml", max_states=300)

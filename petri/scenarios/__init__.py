"""YAML loader and registry for built-in scenarios.

A scenario is a `PetriNet` plus an initial marking. The YAML schema is
intentionally minimal — every field maps 1:1 to a dataclass in `petri.net`:

  name: machine_tending
  description: ...
  places:
    raw:        {label: "raw stock", x: 80, y: 240}
    cnc_free:   {x: 420, y: 420, resource_pool: cnc}
  transitions:
    pick:
      x: 160
      y: 240
      phases:
        - {name: approach, duration: 1}
        - {name: grasp,    duration: 1, manual: true}
      consume:
        - {place: raw,        bind: part}
        - {place: robot_free, bind: robot}
      produce:
        - {place: holding, pack: [part, robot]}
  marking:
    raw:
      - {label: P1}            # plain Token
      - {label: P2}
    robot_free:
      - {resource: robot, id: R1}     # ResourceToken
"""
from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

import yaml
from ruamel.yaml import YAML

from ..net import (
    DeviceCommand, GoalRule, Group, InputArc, MacroTransition, MergeNode, NodeLayout,
    OutputArc, OutputExpr, Pack, PetriNet, Phase, Place, Ref, StateTransition, Transition,
    place_term,
)
from ..tokens import ResourceToken, Token
from world.factory import WORLD_KINDS


SCENARIO_DIR = Path(__file__).parent
SCENARIO_GLOB = "*.yaml"
# Subnet templates live in a directory of this name beside the scenario
# files that use them; list_scenarios() never looks inside it.
SUBNET_DIRNAME = "subnets"
TEMPLATE_KEYS = {"description", "ports", "places", "transitions", "marking"}


# --------------------------------------------------------------------------- #
# Loader                                                                       #
# --------------------------------------------------------------------------- #

class ScenarioLoadError(ValueError):
    """Raised when a YAML scenario fails to load."""


def load_scenario(path: Path) -> PetriNet:
    """Parse a YAML scenario file into a PetriNet with its initial marking."""
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, Mapping):
        raise ScenarioLoadError(f"{path}: top-level must be a mapping")
    raw = _expand_subnets(raw, path.parent / SUBNET_DIRNAME)

    net = PetriNet(
        name=str(raw.get("name", path.stem)),
        description=str(raw.get("description", "")),
    )
    for pid, spec in (raw.get("places") or {}).items():
        net.add_place(_build_place(pid, spec or {}))
    for mid, spec in (raw.get("merges") or {}).items():
        net.add_merge(_build_merge(mid, spec or {}))
    for tid, spec in (raw.get("transitions") or {}).items():
        net.add_transition(_build_transition(tid, spec or {}))

    for gid, spec in (raw.get("groups") or {}).items():
        net.groups[gid] = Group(
            id=gid,
            label=_label(spec, gid),
            children=list(spec.get("children", [])),
            subnet=str(spec.get("subnet", "")),
        )

    for mid, spec in (raw.get("macro_transitions") or {}).items():
        children = list(spec.get("children", []))
        # Validate that all children exist
        missing = [cid for cid in children if cid not in net.transitions]
        if missing:
            raise ScenarioLoadError(
                f"macro transition {mid!r} references unknown transitions: {missing}"
            )
        net.macro_transitions[mid] = MacroTransition(
            id=mid,
            label=_label(spec, mid),
            children=children,
            layout=NodeLayout(float(spec.get("x", 0)), float(spec.get("y", 0))),
        )

    for rule in raw.get("goals") or []:
        if "when" not in rule or "goal" not in rule:
            raise ScenarioLoadError(f"goal rule must have 'when' and 'goal': {rule}")
        net.goals.append(GoalRule(when=str(rule["when"]), goal=str(rule["goal"])))

    raw_devices = raw.get("devices")
    if raw_devices is None:
        raw_devices = {}
    if not isinstance(raw_devices, Mapping):
        raise ScenarioLoadError(
            f"devices must be a mapping of device id to command list, "
            f"got {type(raw_devices).__name__}: {raw_devices}")
    for did, commands in raw_devices.items():
        net.devices[str(did)] = {str(c) for c in commands}

    raw_world = raw.get("world")
    if raw_world is None:
        raw_world = {}
    if not isinstance(raw_world, Mapping):
        raise ScenarioLoadError(
            f"world must be a mapping of device id to {{kind: ...}}, "
            f"got {type(raw_world).__name__}: {raw_world}")
    for did, spec in raw_world.items():
        if not isinstance(spec, Mapping) or "kind" not in spec:
            raise ScenarioLoadError(
                f"world device {did!r} must declare a kind, got: {spec}")
        kind = str(spec["kind"])
        if kind not in WORLD_KINDS:
            raise ScenarioLoadError(
                f"world device {did!r}: unknown kind {kind!r} "
                f"(known: {sorted(WORLD_KINDS)})")
        net.world_spec[str(did)] = {"kind": kind}

    # Apply initial marking after structure is in place.
    for pid, tokens in (raw.get("marking") or {}).items():
        if pid not in net.places:
            raise ScenarioLoadError(f"marking references unknown place: {pid!r}")
        place = net.places[pid]
        for tspec in tokens:
            if isinstance(tspec, (str, int)):
                # A bare id in a pool: a resource of the pool's type.
                if not place.resource_pool:
                    raise ScenarioLoadError(
                        f"marking {pid!r}: {tspec!r} is a bare id, but {pid!r} is no "
                        f"resource_pool to say what it is")
                place.add(ResourceToken(resource_type=str(place.resource_pool),
                                        resource_id=str(tspec)))
                continue
            place.add(_build_token(tspec))

    _validate_phase_devices(net)
    return net


def _tokens_binding(net: PetriNet, t: Transition, var: str) -> Optional[List[Token]]:
    """Initial-marking tokens that could bind *var*, or None if it is unbound.

    An empty list means the variable is bound but its place starts empty —
    nothing to check from here.
    """
    if var not in t.bound_vars():
        return None
    tokens: List[Token] = []
    for arc in t.consume:
        place = net.places.get(arc.place)
        if place is None:          # merge node — not enumerable at load
            continue
        if arc.bind == var:
            tokens.extend(place.tokens)
        for role, bound in (arc.unpack or {}).items():
            if bound == var:
                tokens.extend(
                    tok.parts[role] for tok in place.tokens if role in tok.parts
                )
    return tokens


# --------------------------------------------------------------------------- #
# Subnets: templates expanded into the parent net at load                     #
# --------------------------------------------------------------------------- #

def _expand_subnets(raw: Mapping[str, Any], subnet_dir: Path) -> Dict[str, Any]:
    """Replace each `use:` entry by a copy of its template, spliced in.

    A template is a small net with named `ports`. An instance maps each port
    to one of the parent's places; the template's own places and transitions
    are copied under the instance's name (`load_chuck.clamp`), placed
    relative to the instance's x/y, and grouped under it. Everything past
    this point — engine, analysis, UI — sees an ordinary flat net.

    A template may name only its ports and its own places, in arcs and in
    conditions alike; anything else is refused, so it cannot reach into a
    parent it does not know.
    """
    uses = raw.get("use") or {}
    if not uses:
        return dict(raw)
    out: Dict[str, Any] = {k: v for k, v in raw.items() if k != "use"}
    places = dict(raw.get("places") or {})
    transitions = dict(raw.get("transitions") or {})
    marking = {k: list(v) for k, v in (raw.get("marking") or {}).items()}
    groups = dict(raw.get("groups") or {})
    for inst, spec in uses.items():
        where = f"use {inst!r}"
        if not isinstance(spec, Mapping) or "subnet" not in spec:
            raise ScenarioLoadError(f"{where}: needs a subnet to use")
        tpl = _load_template(subnet_dir, str(spec["subnet"]), where)
        declared = list(tpl.get("ports") or [])
        given = dict(spec.get("ports") or {})
        missing = sorted(set(declared) - set(given))
        extra = sorted(set(given) - set(declared))
        if missing or extra:
            raise ScenarioLoadError(f"{where}: ports {spec['subnet']!r} declares {declared}; "
                                    f"missing {missing}, unknown {extra}")
        own = {pid: f"{inst}.{pid}" for pid in (tpl.get("places") or {})}
        names = {**{port: str(given[port]) for port in declared}, **own}
        dx, dy = float(spec.get("x", 0)), float(spec.get("y", 0))
        children: List[str] = []

        def place_of(name: str, context: str) -> str:
            if name not in names:
                raise ScenarioLoadError(
                    f"{where}: {context} names {name!r}, which is neither a port of "
                    f"{spec['subnet']!r} nor one of its places")
            return names[name]

        def fresh(nid: str) -> str:
            new = f"{inst}.{nid}"
            if new in places or new in transitions:
                raise ScenarioLoadError(f"{where}: {new!r} is already in the net")
            children.append(new)
            return new

        def moved(node: Mapping[str, Any], nid: str) -> Dict[str, Any]:
            node = dict(node or {})
            node["x"] = float(node.get("x", 0)) + dx
            node["y"] = float(node.get("y", 0)) + dy
            # Two instances, one template: every node says whose it is.
            node["label"] = f"{_label(node, nid)} ({inst})"
            return node

        for pid, pspec in (tpl.get("places") or {}).items():
            places[fresh(pid)] = moved(pspec, pid)
        for tid, tspec in (tpl.get("transitions") or {}).items():
            t = moved(tspec, tid)
            for side in ("consume", "produce"):
                t[side] = [{**arc, "place": place_of(str(arc["place"]), f"transition {tid!r}")}
                           for arc in (tspec or {}).get(side, [])]
            if (tspec or {}).get("occupies"):
                t["occupies"] = [place_of(str(pid), f"transition {tid!r}")
                                 for pid in tspec["occupies"]]
            if t.get("condition"):
                t["condition"] = _rename_places(str(t["condition"]),
                                                lambda n: place_of(n, f"transition {tid!r}'s condition"))
            transitions[fresh(tid)] = t
        for pid, toks in (tpl.get("marking") or {}).items():
            if pid not in own:
                raise ScenarioLoadError(f"{where}: a template marks only its own places, not {pid!r}")
            marking.setdefault(own[pid], []).extend(toks)
        groups[inst] = {"label": str(spec.get("label", inst)), "children": children,
                        "subnet": str(spec["subnet"])}
    out.update(places=places, transitions=transitions, marking=marking, groups=groups)
    return out


def _load_template(subnet_dir: Path, name: str, where: str) -> Mapping[str, Any]:
    path = subnet_dir / f"{name}.yaml"
    if not path.exists():
        raise ScenarioLoadError(f"{where}: no subnet {name!r} in {subnet_dir}")
    tpl = yaml.safe_load(path.read_text()) or {}
    unknown = sorted(set(tpl) - TEMPLATE_KEYS)
    if unknown:
        raise ScenarioLoadError(f"subnet {name!r}: unknown keys {unknown} "
                                f"(known: {sorted(TEMPLATE_KEYS)})")
    return tpl


def _rename_places(condition: str, rename) -> str:
    """A condition with every place it names (`place_term`) passed through
    `rename`; bindings and goals pass through unchanged."""
    def term(raw: str) -> str:
        parsed = place_term(raw)
        if parsed is None:
            return raw.strip()
        prefix, name, rest = parsed
        return prefix + rename(name) + rest
    return " | ".join(", ".join(term(x) for x in alt.split(",")) for alt in condition.split("|"))


def _check_device_declared(
    net: PetriNet, device_id: str, command: str, where: str
) -> None:
    if device_id not in net.devices:
        raise ScenarioLoadError(
            f"{where} dispatches to undeclared device {device_id!r} — add it "
            f"to `devices:` (declared: {sorted(net.devices) or 'none'})"
        )
    if command not in net.devices[device_id]:
        raise ScenarioLoadError(
            f"{where}: device {device_id!r} does not declare command "
            f"{command!r} (declares: {sorted(net.devices[device_id])})"
        )


def _check_var_resolves(net: PetriNet, t: Transition, var: str, where: str) -> None:
    """A `$var` reference must be bound, and its tokens must name a device."""
    candidates = _tokens_binding(net, t, var)
    if candidates is None:
        raise ScenarioLoadError(
            f"{where} refers to ${var}, but the transition binds no variable "
            f"{var!r} (binds: {sorted(t.bound_vars())})"
        )
    for tok in candidates:
        if not tok.data.get("device"):
            raise ScenarioLoadError(
                f"{where} refers to ${var}, but token {tok.label()!r}, which "
                f"can bind it, declares no 'device'"
            )


def _validate_phase_devices(net: PetriNet) -> None:
    """Every device a phase dispatches to must be declared in `devices:`.

    A literal `device: arm` is checked straight against the declaration. A
    `$var` reference is checked through the tokens that could bind it in the
    initial marking: each must carry a `device` naming a declared device that
    supports the command.

    Runtime-created tokens are invisible here, so this is a net cast over the
    declarations and the starting marking — enough to catch a typo or a
    missing `devices:` entry at load rather than mid-run, not a proof about
    every possible binding.
    """
    for t in net.transitions.values():
        for phase in t.static_phases:
            cmd = phase.command
            if cmd is None:
                continue
            where = f"transition {t.id!r} phase {phase.name!r}"
            # `$var` in an arg (e.g. `tcp: $gripper`) names an endpoint too,
            # but not one that has to support this command — a tool point is
            # not a capability. Check it resolves; leave capability to `device`.
            for value in cmd.args.values():
                if isinstance(value, str) and value.startswith("$"):
                    _check_var_resolves(net, t, value[1:], where)
            if not cmd.device_id.startswith("$"):
                _check_device_declared(net, cmd.device_id, cmd.name, where)
                continue
            var = cmd.device_id[1:]
            candidates = _tokens_binding(net, t, var)
            if candidates is None:
                raise ScenarioLoadError(
                    f"{where} names device ${var}, but the transition binds no "
                    f"variable {var!r} (binds: {sorted(t.bound_vars())})"
                )
            for tok in candidates:
                device_id = tok.data.get("device")
                if not device_id:
                    raise ScenarioLoadError(
                        f"{where} names device ${var}, but token "
                        f"{tok.label()!r}, which can bind it, declares no "
                        f"'device' — a leased device must say which endpoint "
                        f"it authorises"
                    )
                _check_device_declared(net, str(device_id), cmd.name, where)


def list_scenarios(directory: Path = SCENARIO_DIR) -> Dict[str, Path]:
    """Return {scenario_id: path} for every YAML in the scenarios directory."""
    return {p.stem: p for p in sorted(directory.glob(SCENARIO_GLOB))}


def override_source_parts(net: PetriNet, parts: Optional[int]) -> None:
    """Replace the `source` place's initial tokens with `parts` raw parts.

    Lets the CLI scale a scenario's raw stock without editing the YAML. Each
    new part is a copy of the first declared one under a fresh label, so
    scaled stock is the same kind of token the net was written for.
    No-op when `parts` is None (or the net has no `source` place). Call on
    every net the world model and the engine are built from so the two never
    diverge on raw-stock count.
    """
    if parts is None:
        return
    src = net.places.get("source")
    if src is None:
        return
    # Through the marking API: Place.add/remove are the sole maintainers of
    # merge views and the capacity check — assigning src.tokens directly
    # left any merge over `source` staring at the old tokens.
    template = src.tokens[0] if src.tokens else Token(
        kind="part", data=MappingProxyType({"state": "raw"}))
    for tok in list(src.tokens):
        src.remove(tok)
    for i in range(parts):
        src.add(Token(kind=template.kind, data=MappingProxyType(
            {**template.data, "label": f"P{i+1}"})))


# --------------------------------------------------------------------------- #
# Builders (one per node kind — small, focused, testable)                     #
# --------------------------------------------------------------------------- #

def _build_merge(mid: str, spec: Mapping[str, Any]) -> MergeNode:
    return MergeNode(
        id=mid,
        label=_label(spec, mid),
        inputs=tuple(spec.get("inputs") or ()),
        layout=NodeLayout(float(spec.get("x", 0)), float(spec.get("y", 0))),
    )


def _label(spec: Mapping[str, Any], nid: str) -> str:
    """A node's label: as written, or its id read aloud — in_chuck, "in chuck"."""
    return str(spec.get("label", nid.replace("_", " ")))


def _build_place(pid: str, spec: Mapping[str, Any]) -> Place:
    return Place(
        id=pid,
        label=_label(spec, pid),
        capacity=spec.get("capacity"),
        layout=NodeLayout(float(spec.get("x", 0)), float(spec.get("y", 0))),
        resource_pool=spec.get("resource_pool"),
    )


def _build_transition(tid: str, spec: Mapping[str, Any]) -> Transition:
    if "ticks" in spec:
        # `ticks: 4` — one phase, named after the move, that many ticks long.
        if "phases" in spec:
            raise ScenarioLoadError(f"transition {tid!r}: give ticks or phases, not both")
        static_phases: Tuple[Phase, ...] = (Phase(tid.rsplit(".", 1)[-1], int(spec["ticks"])),)
    else:
        static_phases = tuple(
            _build_phase(p) for p in spec.get("phases", [])
        ) or (Phase("run", 1),)
    consume = [_build_input_arc(a) for a in spec.get("consume", [])]
    produce = [_build_output_arc(a) for a in spec.get("produce", [])]
    # `occupies: [arm]` — the move holds a token of each place while it
    # runs and puts it back when it lands: a consume and its return.
    for i, pid in enumerate(spec.get("occupies") or []):
        var = f"_occupied{i}"
        consume.append(InputArc(place=str(pid), bind=var))
        produce.append(OutputArc(place=str(pid), expr=Ref(var), is_return=True))
    kwargs = dict(
        id=tid,
        label=_label(spec, tid),
        consume=consume,
        produce=produce,
        static_phases=static_phases,
        layout=NodeLayout(float(spec.get("x", 0)), float(spec.get("y", 0))),
        metadata=dict(spec.get("metadata", {})),
    )
    cond = spec.get("condition")
    if cond is not None:
        kwargs["condition"] = str(cond)
    return Transition(**kwargs)


def _build_command(spec: Any) -> Optional[DeviceCommand]:
    """Parse a phase's `command:` block.

    `device` may name a device directly (`arm`) or reference a bound
    variable (`$gripper`), in which case the device is the one the net
    allocated when it consumed that variable's token.
    """
    if spec is None:
        return None
    if not isinstance(spec, Mapping):
        raise ScenarioLoadError(f"phase command must be a mapping, got {spec!r}")
    device, name = spec.get("device"), spec.get("name")
    if not device or not name:
        raise ScenarioLoadError(
            f"phase command needs both 'device' and 'name': {dict(spec)!r}"
        )
    args = spec.get("args") or {}
    if not isinstance(args, Mapping):
        raise ScenarioLoadError(f"phase command args must be a mapping: {args!r}")
    return DeviceCommand(str(device), str(name), dict(args))


def _build_phase(spec: Mapping[str, Any]) -> Phase:
    command = _build_command(spec.get("command"))
    name = spec.get("name")
    if name is None:
        if command is None:
            raise ScenarioLoadError(f"phase needs a name or a command: {dict(spec)!r}")
        # A command phase names itself after what it dispatches.
        name = f"{command.device_id}.{command.name}"
    return Phase(
        name=str(name),
        duration=int(spec.get("duration", 1)),
        manual=bool(spec.get("manual", False)),
        command=command,
    )


def _build_input_arc(spec: Mapping[str, Any]) -> InputArc:
    raw_unpack = spec.get("unpack") or ()
    optional: Set[str] = set()
    if isinstance(raw_unpack, list):
        unpack = {}
        for r in raw_unpack:
            if isinstance(r, dict):
                # YAML parses ?part in a flow sequence as {part: None}
                # because ? is the complex-key marker.  Extract the key.
                role = next(iter(r))
                optional.add(role)
            elif isinstance(r, str) and r.startswith("?"):
                role = r[1:]
                optional.add(role)
            else:
                role = str(r)
            unpack[role] = role
    elif isinstance(raw_unpack, dict):
        unpack = {}
        for k, v in raw_unpack.items():
            ks = str(k)
            if ks.startswith("?"):
                role = ks[1:]
                optional.add(role)
            else:
                role = ks
            unpack[role] = str(v)
    else:
        unpack = {}
    return InputArc(
        place=str(spec["place"]),
        bind=str(spec["bind"]),
        unpack=unpack,
        optional_roles=optional,
        min_age=int(spec.get("min_age", 0)),
    )


def _parse_transition(spec: Mapping[str, Any]) -> StateTransition:
    """Parse `{ref: p, state: {raw: semi, ...}}` — a ref plus exactly one
    attribute-transition table."""
    attrs = [k for k, v in spec.items() if k != "ref" and isinstance(v, dict)]
    if len(attrs) != 1:
        raise ScenarioLoadError(
            f"state transition must have a ref and exactly one attribute "
            f"table, got {dict(spec)}")
    attr = str(attrs[0])
    table = spec[attr]
    if not isinstance(table, dict):
        raise ScenarioLoadError(
            f"state transition table for {attr!r} must be a dict, "
            f"got {type(table).__name__}: {table}")
    return StateTransition(
        ref=str(spec.get("ref", "")),
        attr=attr,
        table={str(k): str(v) for k, v in table.items()},
    )


def _build_output_arc(spec: Mapping[str, Any]) -> OutputArc:
    if "ref" in spec:
        expr: OutputExpr
        if any(isinstance(v, dict) for k, v in spec.items() if k != "ref"):
            expr = _parse_transition(spec)
        else:
            expr = Ref(str(spec["ref"]))
    elif "pack" in spec:
        raw = spec["pack"]
        if isinstance(raw, list):
            roles = {}
            for r in raw:
                if isinstance(r, dict):
                    # YAML ? complex key: ?part → {part: None}
                    roles[next(iter(r))] = next(iter(r))
                else:
                    roles[r] = r
        elif isinstance(raw, dict):
            roles = {}
            for k, v in raw.items():
                if isinstance(v, list):
                    roles[str(k)] = tuple(str(x) for x in v)
                elif isinstance(v, dict):
                    roles[str(k)] = _parse_transition(v)
                else:
                    roles[str(k)] = str(v)
        else:
            raise ScenarioLoadError(
                f"pack must be a list or dict, got {type(raw).__name__}: {raw}"
            )
        expr = Pack(roles=roles, kind=str(spec.get("kind", "composite")))
    else:
        raise ScenarioLoadError(f"output arc must specify ref or pack: {dict(spec)}")
    guard = spec.get("guard")
    if guard is not None and not isinstance(guard, str):
        raise ScenarioLoadError(f"output arc guard must be a string, got {type(guard).__name__}")
    return OutputArc(
        place=str(spec["place"]),
        expr=expr,
        guard=str(guard) if guard is not None else None,
        is_return=bool(spec.get("is_return", False)),
    )


def _build_token(spec: Mapping[str, Any]) -> Token:
    """Initial-marking token spec — `resource:` makes a ResourceToken,
    `parts:` makes a composite token whose sub-tokens are built recursively."""
    if "resource" in spec:
        return ResourceToken(
            resource_type=str(spec["resource"]),
            resource_id=str(spec.get("id", "")),
            data=_freeze({k: v for k, v in spec.items()
                          if k not in {"resource", "id", "parts"}}),
        )
    if "parts" in spec:
        sub = {k: _build_token(v) for k, v in spec["parts"].items()}
        return Token(
            kind=str(spec.get("kind", "composite")),
            data=_freeze({k: v for k, v in spec.items()
                          if k not in {"kind", "parts"}}),
            parts=MappingProxyType(sub),
        )
    return Token(
        kind=str(spec.get("kind", "part")),
        data=_freeze({k: v for k, v in spec.items() if k != "kind"}),
    )


def _freeze(d: Mapping[str, Any]):
    return MappingProxyType(dict(d))


# --------------------------------------------------------------------------- #
# Serializer — write current layout back to YAML                              #
# --------------------------------------------------------------------------- #

def dump_scenario(net: PetriNet, path: Path) -> None:
    """Write *net* out as a YAML file, using *path* as a template for structure.

    Only the numeric values of ``x``/``y`` in places, transitions, and
    merges are updated.  Everything else — comments, quoting, spacing,
    ``?part`` syntax, alignment — is preserved verbatim via line-level
    surgery on the original text.
    """
    ryaml = YAML()
    ryaml.preserve_quotes = True
    raw = ryaml.load(path.read_text())
    if not isinstance(raw, dict):
        raise ScenarioLoadError(f"{path}: top-level must be a mapping")

    # Collect (line_number, value_start_column, new_value_string) edits
    edits: Dict[int, List[Tuple[int, str]]] = {}

    def _val_str(v: Any) -> str:
        return str(round(v))

    def _collect(key: str, spec: Any, new_val: Any) -> None:
        if key not in spec or not hasattr(spec, "lc"):
            return
        if spec[key] == new_val:
            return
        lc = spec.lc.data[key]
        line_num = lc[0]
        value_start = lc[3]
        edits.setdefault(line_num, []).append((value_start, _val_str(new_val)))

    for pid, spec in (raw.get("places") or {}).items():
        p = net.places.get(pid)
        if p is not None:
            _collect("x", spec, p.layout.x)
            _collect("y", spec, p.layout.y)

    for tid, spec in (raw.get("transitions") or {}).items():
        t = net.transitions.get(tid)
        if t is not None:
            _collect("x", spec, t.layout.x)
            _collect("y", spec, t.layout.y)

    for mid, spec in (raw.get("merges") or {}).items():
        m = net.merges.get(mid)
        if m is not None:
            _collect("x", spec, m.layout.x)
            _collect("y", spec, m.layout.y)

    if not edits:
        return

    lines = path.read_text().split("\n")
    for line_num, line_edits in edits.items():
        line = lines[line_num]
        # Apply right-to-left so earlier column offsets stay valid
        line_edits.sort(key=lambda x: x[0], reverse=True)
        for value_start, new_val in line_edits:
            rest = line[value_start:]
            i = 0
            if i < len(rest) and rest[i] == "-":
                i += 1
            while i < len(rest) and (rest[i].isdigit() or rest[i] == "."):
                i += 1
            old_val = rest[:i]
            line = line[:value_start] + new_val + line[value_start + len(old_val):]
        lines[line_num] = line
    path.write_text("\n".join(lines))

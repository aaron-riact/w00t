"""Static Petri net structure: arcs, places, transitions, layout.

This module is pure data. Runtime concerns live in `petri.engine`.

The arc model is **declarative** (CPN-lite):

    InputArc(place, bind="x", unpack=("part","robot"))
        → consume one token from `place`, bind it to variable `x`.
        → If `unpack` is given, the token must be composite and its
          sub-tokens for those role names are exposed as independent
          variables.

    OutputArc(place, expr=Ref("x") | Pack(("part", "robot")))
        → on completion, deposit a token in `place`. Ref emits the bound
          variable as-is; Pack constructs a composite from named variables.

This shape is small, type-safe, and trivially serialisable to YAML.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple, Union

from .tokens import Token


@dataclass(frozen=True)
class NodeLayout:
    x: float = 0.0
    y: float = 0.0


@dataclass(frozen=True)
class DeviceCommand:
    """A device command a phase issues via the device registry.

    Declared in the scenario. `device_id` and any arg may be a `$var`
    reference to a resource the transition leases; see `Phase.bind`.
    """
    device_id: str
    name: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Phase:
    """A named sub-step of a transition.

    A phase with `manual=True` does NOT auto-advance with ticks; it waits
    for an external `complete_phase` call. This is how an operator confirms
    e.g. "machining done" or "wash finished".

    A phase with `command` set stalls on tick the same way, advancing only
    when the device command terminates (driven by the DeviceMonitor).
    """
    name: str
    duration: int = 1
    manual: bool = False
    command: Optional[DeviceCommand] = None

    def bind(self, binding: Mapping[str, Token]) -> "Phase":
        """Resolve `$var` references against a transition's binding.

        `$gripper` means "the endpoint named by the token the net bound to
        `gripper`" — the resource lease this transition holds. Holding the
        lease is what authorises commanding that device, so it can only ever
        be one the net allocated; there is no second allocator to disagree
        with. The id rides in the token's `data`.

        It resolves in `device` and in command args alike, because a lease
        names its endpoint wherever the endpoint is referred to: `device:
        $gripper` is which gripper to actuate, `tcp: $gripper` is which
        gripper's tool point to position.

        Phases with no `$` reference, or no command, return unchanged.
        """
        cmd = self.command
        if cmd is None:
            return self
        device_id = self._deref(cmd.device_id, binding)
        args = {k: self._deref(v, binding) for k, v in cmd.args.items()}
        if device_id == cmd.device_id and args == dict(cmd.args):
            return self
        name = self.name
        if name == f"{cmd.device_id}.{cmd.name}":  # auto-derived at load
            name = f"{device_id}.{cmd.name}"
        return replace(
            self, name=name,
            command=replace(cmd, device_id=device_id, args=args),
        )

    def _deref(self, value: Any, binding: Mapping[str, Token]) -> Any:
        """`$var` → the device named by the token bound to `var`; else as-is."""
        if not isinstance(value, str) or not value.startswith("$"):
            return value
        var = value[1:]
        tok = binding.get(var)
        if tok is None:
            raise ValueError(
                f"phase '{self.name}' refers to ${var}, but the transition "
                f"binds no variable '{var}' (bound: {sorted(binding)})"
            )
        device_id = tok.data.get("device")
        if not device_id:
            raise ValueError(
                f"phase '{self.name}' refers to ${var}, but the token bound "
                f"to '{var}' ({tok.label()}) declares no 'device'"
            )
        return str(device_id)

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "name": self.name, "duration": self.duration, "manual": self.manual,
        }
        if self.command is not None:
            d["command"] = {
                "device": self.command.device_id,
                "name": self.command.name,
                "args": dict(self.command.args),
            }
        return d


# --------------------------------------------------------------------------- #
# Merge node (virtual place)                                                  #
# --------------------------------------------------------------------------- #

@dataclass
class MergeNode:
    """A virtual place that presents the union of its input places' tokens.

    The `tokens` list is maintained by `Place.add` / `Place.remove` on
    the merge's input places.  This gives O(1) insertion-order FIFO
    semantics: tokens appear in the merge view in the order they entered
    any input place, which is true arrival order.

    This is a simplified OR-join (YAWL, 2003) — no synchronisation, just
    a union of witness markings.  In the UI it renders as a diamond.
    """
    id: str
    label: str = ""
    inputs: Tuple[str, ...] = ()
    layout: NodeLayout = field(default_factory=NodeLayout)
    tokens: List[Token] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "inputs": list(self.inputs),
            "layout": {"x": self.layout.x, "y": self.layout.y},
        }


# --------------------------------------------------------------------------- #
# The places a condition names                                                #
# --------------------------------------------------------------------------- #

def place_term(term: str) -> Optional[Tuple[str, str, str]]:
    """A condition term as (prefix, place, rest), or None if it names no place.

    The grammar's place terms are `place`, `!place`, `?place.role…` and
    `?!place.role…`; `?var` (no dot), `$…` and `@goal …` name bindings and
    goals, not places."""
    t = term.strip()
    if not t or t.startswith("$") or t.startswith("@goal"):
        return None
    prefix = next(p for p in ("?!", "?", "!", "") if t.startswith(p))
    body = t[len(prefix):]
    if prefix.startswith("?") and "." not in body:
        return None                                # a binding variable
    name = body.split(".", 1)[0]
    return prefix, name, body[len(name):]


def condition_places(condition: str) -> List[Tuple[str, bool]]:
    """The places a condition tests, each once, with whether the test is
    negated (`!place`, `?!place…`) — read and inhibitor arcs on the graph."""
    out: List[Tuple[str, bool]] = []
    for alt in condition.split("|"):
        for raw in alt.split(","):
            parsed = place_term(raw)
            if parsed and (parsed[1], "!" in parsed[0]) not in out:
                out.append((parsed[1], "!" in parsed[0]))
    return out


# --------------------------------------------------------------------------- #
# Group (visual-only container)                                               #
# --------------------------------------------------------------------------- #


@dataclass
class MacroTransition:
    """A visual grouping of transitions that share the same place pair.

    Macros render as a single box containing child-transition buttons.
    The macro has no arcs of its own — arcs are derived from its children
    and routed to/from the macro box instead of individual child boxes.
    Children fire independently; the macro is purely presentational.
    """
    id: str
    label: str = ""
    children: List[str] = field(default_factory=list)
    layout: NodeLayout = field(default_factory=NodeLayout)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "children": list(self.children),
            "layout": {"x": self.layout.x, "y": self.layout.y},
        }


@dataclass
class Group:
    """A visual-only container that draws a box around a set of nodes.

    Groups have no semantic meaning in the Petri net — they only affect
    rendering.  The bounding box is computed from the children's absolute
    positions on the frontend (no stored layout).  Dragging a group moves
    all of its children.

    Children may reference places, transitions, merges, or other groups
    (arbitrary nesting).

    A group made by `use:` names the subnet it is an instance of; the UI
    draws such a group closed, as one box, until it is opened.
    """
    id: str
    label: str = ""
    children: List[str] = field(default_factory=list)
    subnet: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "id": self.id,
            "label": self.label,
            "children": list(self.children),
        }
        if self.subnet:
            d["subnet"] = self.subnet
        return d


# --------------------------------------------------------------------------- #
# Output expressions                                                          #
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Ref:
    """Emit the bound token under variable `name`."""
    name: str


@dataclass(frozen=True)
class Pack:
    """Emit a composite token whose roles map to bound variable names.

    `roles` is a dict mapping role name → variable name, → a tuple of
    variable names meaning "first one that is bound wins" (pass-through
    fallback: the role keeps its previous value if nothing advanced), or
    → a `StateTransition` advancing one attribute of the bound token.
    When the role and variable names are identical, serialise as a
    list for readability (backward-compatible YAML).
    """
    roles: Dict[str, Union[str, Tuple[str, ...], "StateTransition"]] = field(default_factory=dict)
    kind: str = "composite"


@dataclass(frozen=True)
class StateTransition:
    """Emit the token bound to `ref` with an attribute advanced through a
    transition table: table[current] → next; a missing key (or absent
    attribute) leaves the value untouched.

    `attr` defaults to "state". Rides either as a top-level output
    expression or as a pack-role value, e.g.
    `part: {ref: p, state: {raw: semi, semi: done, done: done}}`.
    """
    ref: str
    attr: str = "state"
    table: Mapping[str, str] = field(default_factory=dict)


OutputExpr = Union[Ref, Pack, StateTransition]


# --------------------------------------------------------------------------- #
# Goal rules                                                                    #
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class GoalRule:
    """A decision-table rule for a strategic resource.

    When the *global* predicate `when` holds (evaluated against the whole
    marking), the resource should pursue `goal`. Rules are consulted in
    order; the first match wins. The goal latches while its rule's `when`
    still holds and clears (trigger-expiry) the moment it stops — so the
    decision is re-made only when the previous decision's justification
    expires.
    """
    when: str
    goal: str


# --------------------------------------------------------------------------- #
# Arcs                                                                        #
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class InputArc:
    place: str
    bind: str
    unpack: Dict[str, str] = field(default_factory=dict)  # role → var
    optional_roles: Set[str] = field(default_factory=set)  # subset of unpack keys
    # Tokens younger than `min_age` (in ticks since they entered the place)
    # are not eligible to satisfy this arc. 0 = no dwell-time guard.
    min_age: int = 0

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"place": self.place, "bind": self.bind}
        if self.unpack:
            needs_dict = not all(k == v for k, v in self.unpack.items())
            if needs_dict:
                items = {}
                for role, var in self.unpack.items():
                    key = f"?{role}" if role in self.optional_roles else role
                    items[key] = var
                d["unpack"] = items
            else:
                items = []
                for role in self.unpack:
                    items.append(f"?{role}" if role in self.optional_roles else role)
                d["unpack"] = items
        if self.min_age:
            d["min_age"] = self.min_age
        return d


@dataclass(frozen=True)
class OutputArc:
    place: str
    expr: OutputExpr
    # If set, this output arc only fires when a token bound in the
    # transition has `resource_id == guard`. Same principle as CPN
    # arc expressions — a simple conditional routing predicate.
    guard: Optional[str] = None
    # Display hint: arc represents a resource returning home; the UI may
    # toggle these off to declutter.
    is_return: bool = False

    def to_dict(self) -> Dict[str, Any]:
        if isinstance(self.expr, Ref):
            e: Dict[str, Any] = {"ref": self.expr.name}
        elif isinstance(self.expr, StateTransition):
            e = {**{"ref": self.expr.ref}, self.expr.attr: dict(self.expr.table)}
        else:
            roles = self.expr.roles
            if all(k == v for k, v in roles.items()):
                e = {"pack": list(roles.keys()), "kind": self.expr.kind}
            else:
                e = {
                    "pack": {
                        k: ({"ref": v.ref, v.attr: dict(v.table)}
                            if isinstance(v, StateTransition)
                            else (list(v) if isinstance(v, tuple) else v))
                        for k, v in roles.items()
                    },
                    "kind": self.expr.kind,
                }
        d: Dict[str, Any] = {"place": self.place, "expr": e, "is_return": self.is_return}
        if self.guard is not None:
            d["guard"] = self.guard
        return d


# --------------------------------------------------------------------------- #
# Places                                                                      #
# --------------------------------------------------------------------------- #

@dataclass
class Place:
    id: str
    label: str = ""
    capacity: Optional[int] = None
    tokens: List[Token] = field(default_factory=list)
    layout: NodeLayout = field(default_factory=NodeLayout)
    # Free tokens of these resource types live in this place. Optional
    # display hint that the UI uses to render the resource panel.
    resource_pool: Optional[str] = None
    # Merge nodes that read from this place.  Maintained by
    # PetriNet.add_merge; Place.add / Place.remove push changes
    # through to each merge's token list automatically.
    merge_views: List[MergeNode] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id

    def add(self, token: Token) -> None:
        if self.capacity is not None and len(self.tokens) >= self.capacity:
            raise OverflowError(f"place '{self.id}' is at capacity {self.capacity}")
        self.tokens.append(token)
        for mv in self.merge_views:
            mv.tokens.append(token)

    def remove(self, token: Token) -> None:
        self.tokens.remove(token)
        for mv in self.merge_views:
            # Place tokens age independently (new object, same id),
            # so match merge-entries by id rather than object identity.
            for i, t in enumerate(mv.tokens):
                if t.id == token.id:
                    del mv.tokens[i]
                    break

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "capacity": self.capacity,
            "tokens": [t.to_dict() for t in self.tokens],
            "layout": {"x": self.layout.x, "y": self.layout.y},
            "resource_pool": self.resource_pool,
        }


# --------------------------------------------------------------------------- #
# Transitions                                                                 #
# --------------------------------------------------------------------------- #

Guard = Callable[[Mapping[str, Token]], bool]


def _truthy(_b: Mapping[str, Token]) -> bool:
    return True


@dataclass
class Transition:
    id: str
    label: str = ""
    consume: List[InputArc] = field(default_factory=list)
    produce: List[OutputArc] = field(default_factory=list)
    guard: Guard = field(default=_truthy)
    condition: str = ""  # "?var | !place" — checked after binding, before guard
    static_phases: Tuple[Phase, ...] = field(
        default_factory=lambda: (Phase("run", duration=1),)
    )
    layout: NodeLayout = field(default_factory=NodeLayout)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id
        # Normalize whatever the caller passed to the immutable tuple.
        sp = self.static_phases or (Phase("run", duration=1),)
        object.__setattr__(self, "static_phases", tuple(sp))
        self._validate()

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "static_phases" and hasattr(self, name):
            raise TypeError("Transition.static_phases is immutable")
        super().__setattr__(name, value)

    def bound_vars(self) -> Set[str]:
        """Every variable the consume arcs bind, unpacked roles included."""
        names: Set[str] = set()
        for a in self.consume:
            names.add(a.bind)
            names.update(a.unpack.values())
        return names

    def _validate(self) -> None:
        bound: set[str] = set()
        for a in self.consume:
            if a.bind in bound:
                raise ValueError(
                    f"transition {self.id!r}: variable {a.bind!r} bound twice"
                )
            bound.add(a.bind)
            for role, var in a.unpack.items():
                if var in bound and role not in a.optional_roles:
                    raise ValueError(
                        f"transition {self.id!r}: unpack variable {var!r} "
                        f"shadows existing var"
                    )
                bound.add(var)
        for a in self.produce:
            if isinstance(a.expr, Ref):
                base = a.expr.name.split(".")[0]
                if base not in bound:
                    raise ValueError(
                        f"transition {self.id!r}: output ref {a.expr.name!r} "
                        f"is not bound by any input arc"
                    )
            elif isinstance(a.expr, StateTransition):
                base = a.expr.ref.split(".")[0]
                if base not in bound:
                    raise ValueError(
                        f"transition {self.id!r}: state transition {a.expr.ref!r} "
                        f"is not bound by any input arc"
                    )
            else:
                candidates: List[str] = []
                for var in a.expr.roles.values():
                    if isinstance(var, StateTransition):
                        candidates.append(var.ref)
                    else:
                        candidates.extend(var if isinstance(var, tuple) else (var,))
                missing = [
                    var for var in candidates
                    if var.split(".")[0] not in bound
                ]
                if missing:
                    raise ValueError(
                        f"transition {self.id!r}: pack roles reference "
                        f"unbound variables {missing}"
                    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "consume": [a.to_dict() for a in self.consume],
            "produce": [a.to_dict() for a in self.produce],
            "phases": [p.to_dict() for p in self.static_phases],
            "layout": {"x": self.layout.x, "y": self.layout.y},
            "metadata": dict(self.metadata),
        }


# --------------------------------------------------------------------------- #
# Net                                                                         #
# --------------------------------------------------------------------------- #

@dataclass
class PetriNet:
    name: str = "net"
    description: str = ""
    places: Dict[str, Place] = field(default_factory=dict)
    transitions: Dict[str, Transition] = field(default_factory=dict)
    merges: Dict[str, MergeNode] = field(default_factory=dict)
    groups: Dict[str, Group] = field(default_factory=dict)
    macro_transitions: Dict[str, MacroTransition] = field(default_factory=dict)
    goals: List[GoalRule] = field(default_factory=list)
    # Device requirements: device id -> set of command names the net needs.
    # Provisioning validates each against the device's supported_commands()
    # and binds it — loudly, before anything moves.
    devices: Dict[str, Set[str]] = field(default_factory=dict)
    # World-model declaration: device id -> {kind: ...}. Declares the drivers
    # available to this scenario; the factory builds adapters from it.
    world_spec: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def add_place(self, place: Place) -> Place:
        if place.id in self.places:
            raise ValueError(f"duplicate place id: {place.id}")
        self.places[place.id] = place
        return place

    def add_transition(self, transition: Transition) -> Transition:
        if transition.id in self.transitions:
            raise ValueError(f"duplicate transition id: {transition.id}")
        for arc in transition.consume:
            if arc.place not in self.places and arc.place not in self.merges:
                raise ValueError(f"unknown input place/merge: {arc.place}")
        for arc in transition.produce:
            if arc.place not in self.places:
                raise ValueError(f"unknown output place: {arc.place}")
        self.transitions[transition.id] = transition
        return transition

    def add_merge(self, merge: MergeNode) -> MergeNode:
        if merge.id in self.merges:
            raise ValueError(f"duplicate merge id: {merge.id}")
        if merge.id in self.places:
            raise ValueError(f"merge id conflicts with place: {merge.id}")
        for pid in merge.inputs:
            if pid not in self.places:
                raise ValueError(f"merge references unknown place: {pid}")
        # Wire the merge as a view on each input place so that
        # Place.add / Place.remove automatically maintain merge.tokens.
        for pid in merge.inputs:
            self.places[pid].merge_views.append(merge)
        self.merges[merge.id] = merge
        return merge

    def arcs(self) -> List[Dict[str, Any]]:
        """Display-only arc list, derived from declarative inscriptions."""
        out: List[Dict[str, Any]] = []

        # Collect IDs of transitions that are children of a macro.
        macro_children: set[str] = set()
        for macro in self.macro_transitions.values():
            macro_children.update(macro.children)

        def reads(condition: Optional[str], dst: str) -> None:
            """What a condition tests, drawn: it takes no token."""
            for pid, negated in condition_places(condition or ""):
                place = self.places.get(pid)
                out.append({
                    "src": pid, "dst": dst, "kind": "inhibit" if negated else "read",
                    "is_return": False,
                    "is_resource": bool(place and place.resource_pool),
                })

        for t in self.transitions.values():
            if t.id in macro_children:
                continue  # rendered via its parent macro
            reads(t.condition, t.id)
            for arc in t.consume:
                src_place = self.places.get(arc.place)
                d: Dict[str, Any] = {
                    "src": arc.place, "dst": t.id, "kind": "in",
                    "bind": arc.bind, "is_return": False,
                    "is_resource": bool(src_place and src_place.resource_pool),
                }
                if arc.min_age:
                    d["min_age"] = arc.min_age
                out.append(d)
            for arc in t.produce:
                dst_place = self.places.get(arc.place)
                d: Dict[str, Any] = {
                    "src": t.id, "dst": arc.place, "kind": "out",
                    "is_return": arc.is_return,
                    "is_resource": bool(dst_place and dst_place.resource_pool),
                }
                if arc.guard is not None:
                    d["guard"] = arc.guard
                out.append(d)

        # Macro-level arcs — union of each macro's children arcs.
        for macro_id, macro in self.macro_transitions.items():
            in_places: Dict[str, Dict[str, Any]] = {}
            out_places: Dict[str, Dict[str, Any]] = {}
            for child_id in macro.children:
                child = self.transitions.get(child_id)
                if child is None:
                    continue
                reads(child.condition, macro_id)
                for arc in child.consume:
                    if arc.place not in in_places:
                        src_place = self.places.get(arc.place)
                        in_places[arc.place] = {
                            "is_resource": bool(src_place and src_place.resource_pool),
                        }
                for arc in child.produce:
                    if arc.place not in out_places:
                        dst_place = self.places.get(arc.place)
                        out_places[arc.place] = {
                            "is_resource": bool(dst_place and dst_place.resource_pool),
                            "is_return": arc.is_return,
                        }
            for place_id, props in in_places.items():
                out.append({
                    "src": place_id, "dst": macro_id, "kind": "in",
                    "is_return": False,
                    "is_resource": props["is_resource"],
                })
            for place_id, props in out_places.items():
                out.append({
                    "src": macro_id, "dst": place_id, "kind": "out",
                    "is_return": props.get("is_return", False),
                    "is_resource": props.get("is_resource", False),
                })

        # Virtual arcs from merge input places to the merge node.
        for mid, merge in self.merges.items():
            for pid in merge.inputs:
                out.append({"src": pid, "dst": mid, "kind": "merge_in"})
        return out

    def part_states(self) -> List[str]:
        """The states the net's `state` tables move parts through, in order.

        Read from every StateTransition on `state` — `{raw: semi, semi: done,
        done: done}` gives raw, semi, done. A state comes after every state
        that leads to it; ties keep the order they are first written in.
        Self-loops are ignored; a cycle keeps its written order."""
        edges: List[Tuple[str, str]] = []
        for t in self.transitions.values():
            for arc in t.produce:
                exprs = ([arc.expr] if isinstance(arc.expr, StateTransition) else
                         [v for v in arc.expr.roles.values() if isinstance(v, StateTransition)]
                         if isinstance(arc.expr, Pack) else [])
                edges += [(a, b) for e in exprs if e.attr == "state"
                          for a, b in e.table.items() if a != b]
        states = list(dict.fromkeys(s for edge in edges for s in edge))
        into = {s: {a for a, b in edges if b == s} for s in states}
        order: List[str] = []
        while len(order) < len(states):
            ready = [s for s in states if s not in order and into[s] <= set(order)]
            order.append((ready or [s for s in states if s not in order])[0])
        return order

    def with_layout(self, layouts: Mapping[str, Mapping[str, float]]) -> "PetriNet":
        """Return a copy with positions overridden from a {id: {x,y}} map."""
        def new_layout(node_id: str, current: NodeLayout) -> NodeLayout:
            override = layouts.get(node_id)
            if override is None:
                return current
            return NodeLayout(
                x=float(override.get("x", current.x)),
                y=float(override.get("y", current.y)),
            )
        return replace(
            self,
            places={
                pid: replace(p, layout=new_layout(pid, p.layout))
                for pid, p in self.places.items()
            },
            transitions={
                tid: replace(t, layout=new_layout(tid, t.layout))
                for tid, t in self.transitions.items()
            },
            merges={
                mid: replace(m, layout=new_layout(mid, m.layout))
                for mid, m in self.merges.items()
            },
            macro_transitions={
                mid: replace(m, layout=new_layout(mid, m.layout))
                for mid, m in self.macro_transitions.items()
            },
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "places": [p.to_dict() for p in self.places.values()],
            "transitions": [t.to_dict() for t in self.transitions.values()],
            "merges": [m.to_dict() for m in self.merges.values()],
            "groups": [g.to_dict() for g in self.groups.values()],
            "macro_transitions": [m.to_dict() for m in self.macro_transitions.values()],
            "goals": [{"when": r.when, "goal": r.goal} for r in self.goals],
            "part_states": self.part_states(),
            "devices": {did: sorted(cmds) for did, cmds in self.devices.items()},
            "world_spec": {did: dict(spec) for did, spec in self.world_spec.items()},
            "arcs": self.arcs(),
        }
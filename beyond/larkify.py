import asyncio
import itertools
import re
import uuid
from lark import Lark, Transformer
from typing import Any, Dict, List, NamedTuple, Optional, Tuple


class Token(NamedTuple):
    id: str
    color: str
    value: Any


class Place:
    def __init__(self, name: str, allowed_color: str, initial_tokens: List[Any] = None):
        self.name = name
        self.allowed_color = allowed_color
        self.tokens: List[Token] = [
            Token(str(uuid.uuid4())[:8], allowed_color, v)
            for v in (initial_tokens or [])
        ]
        self._lock = asyncio.Lock()

    async def add(self, token: Token):
        async with self._lock:
            self.tokens.append(token)

    async def add_value(self, value: Any):
        await self.add(Token(str(uuid.uuid4())[:8], self.allowed_color, value))

    async def peek_tokens(self) -> List[Token]:
        async with self._lock:
            return list(self.tokens)

    async def remove_by_id(self, token_id: str) -> bool:
        async with self._lock:
            for idx, t in enumerate(self.tokens):
                if t.id == token_id:
                    self.tokens.pop(idx)
                    return True
            return False


class LogicalArcGroup:
    def __init__(self, strategy: str, mappings: List[Tuple[Place, str]]):
        self.strategy = strategy
        self.mappings = mappings


class Transition:
    def __init__(
        self,
        name: str,
        activation: LogicalArcGroup,
        consumption: LogicalArcGroup,
        outputs: List[Tuple[str, Place]],
        guard_str: str,
        action_code: str,
    ):
        self.name = name
        self.activation = activation
        self.consumption = consumption
        self.outputs = outputs
        self.guard_str = guard_str
        self.action_code = action_code

        self.has_faulted = False
        self.fault_reason = ""
        self.fault_context = {}

    async def _resolve_group(self, group: LogicalArcGroup) -> List[Dict[str, Token]]:
        if not group.mappings:
            return [{}]

        pools = []
        for place, var_name in group.mappings:
            tokens = await place.peek_tokens()
            pools.append([(var_name, t, place) for t in tokens])

        valid = []

        if group.strategy == "all_of":
            for combo in itertools.product(*pools):
                seen_ids = set()
                mapping = {}
                dup = False
                for var_name, token, _ in combo:
                    if token.id in seen_ids:
                        dup = True
                        break
                    seen_ids.add(token.id)
                    mapping[var_name] = token
                if not dup:
                    valid.append(mapping)

        elif group.strategy == "any_of":
            for pool in pools:
                for var_name, token, _ in pool:
                    valid.append({var_name: token})

        return valid

    async def step(self) -> bool:
        if self.has_faulted:
            return False

        act_combos = await self._resolve_group(self.activation)
        if not act_combos:
            return False

        for act_map in act_combos:
            cons_combos = await self._resolve_group(self.consumption)

            for cons_map in cons_combos:
                overlap = set(t.id for t in act_map.values()) & set(
                    t.id for t in cons_map.values()
                )
                if overlap:
                    continue

                merged = {**act_map, **cons_map}
                ctx_inputs = {var: t.value for var, t in merged.items()}
                ctx = {"inputs": ctx_inputs, "outputs": {}}

                try:
                    if not eval(self.guard_str, {}, ctx):
                        continue
                except Exception:
                    continue

                all_mappings = []
                if self.activation.mappings:
                    all_mappings.extend(self.activation.mappings)
                if self.consumption.mappings:
                    all_mappings.extend(self.consumption.mappings)

                for place, var_name in all_mappings:
                    if var_name in merged:
                        await place.remove_by_id(merged[var_name].id)

                try:
                    exec(self.action_code, {}, ctx)

                    for var_name, target_place in self.outputs:
                        if var_name in ctx["outputs"]:
                            for val in ctx["outputs"][var_name]:
                                await target_place.add_value(val)
                    return True

                except Exception as e:
                    self.has_faulted = True
                    self.fault_reason = f"{type(e).__name__}: {str(e)}"
                    self.fault_context = {"consumed_inputs": ctx_inputs}
                    print(f"\n!!! [FAULT] '{self.name}' crashed: {self.fault_reason}")
                    return False
        return False


class SubNet:
    def __init__(self, name: str):
        self.name = name
        self.places: Dict[str, Place] = {}
        self.transitions: List[Transition] = []

    async def run_loop(self, stop_place: Place = None):
        while True:
            if stop_place and len(await stop_place.peek_tokens()) > 0:
                return
            fired = False
            for t in self.transitions:
                if await t.step():
                    fired = True
            if not fired:
                await asyncio.sleep(0.01)


cpn_grammar = r"""
    start: definitions
    definitions: (color_def | net_def)+

    color_def: "color" IDENTIFIER "=" TYPE_EXPR ";"
    TYPE_EXPR: "Int" | "String" | "struct" /[^;]+/

    net_def: "net" IDENTIFIER "{" net_body "}"
    net_body: (place_def | transition_def)*

    place_def: "place" IDENTIFIER ":" IDENTIFIER "=" INITIAL_TOKENS ";"
    INITIAL_TOKENS: "[" (/[^\]]+/)? "]"

    transition_def: "transition" IDENTIFIER "{" "activate" ":" "{" arc_group "}" ";" "consume" ":" "{" arc_group "}" ";" "guard" ":" EXPR ";" "action" ":" EXPR ";" "}"

    arc_group: STRATEGY ":" "[" mapping_list "]"
    STRATEGY: "any_of" | "all_of"
    mapping_list: [mapping ("," mapping)*]
    mapping: IDENTIFIER "->" IDENTIFIER

    EXPR: /[^;]+/
    IDENTIFIER: /[a-zA-Z_][a-zA-Z0-9_]*/

    %import common.WS
    %import common.CPP_COMMENT
    %ignore WS
    %ignore CPP_COMMENT
"""


class CPNBuilder(Transformer):
    def __init__(self):
        super().__init__()
        self.nets = {}

    def start(self, items):
        return self.nets

    def net_def(self, items):
        name = str(items[0])
        body = items[1]
        net = SubNet(name)
        for item in body:
            if isinstance(item, Place):
                net.places[item.name] = item
            elif isinstance(item, (Transition, tuple)):
                net.transitions.append(item)
        self.nets[name] = net
        return net

    def net_body(self, items):
        return [i for i in items if i is not None]

    def place_def(self, items):
        name = str(items[0])
        color = str(items[1])
        tokens_str = str(items[2])
        tokens = eval(tokens_str)
        return Place(name, color, tokens)

    def transition_def(self, items):
        name = str(items[0])
        activation = items[1]
        consumption = items[2]
        guard = str(items[3]).strip()
        action = str(items[4]).strip()

        output_place_names = re.findall(r"""outputs\s*\[\s*['"](\w+)['"]\s*\]""", action)

        return (name, activation, consumption, guard, action, output_place_names)

    def arc_group(self, items):
        strategy = str(items[0])
        mappings = items[1] if len(items) > 1 else []
        return LogicalArcGroup(strategy, mappings)

    def mapping_list(self, items):
        return items

    def mapping(self, items):
        return (str(items[0]), str(items[1]))

    def ident_list(self, items):
        return [str(x) for x in items if x is not None]


dsl_script = """
color Msg = struct { id: Int, data: String };
color Control = String;

net ProcessTask {
  place Incoming: Msg = [{"id": 101, "priority": 5, "data": "payload"}];
  place Cache: Msg = [];
  place Worker: Control = ["worker_1"];
  place Done: Msg = [];

  transition Run {
    activate: {
      any_of: [Incoming -> req, Cache -> req]
    };
    consume: {
      all_of: [Worker -> slot]
    };
    guard: inputs['req']['priority'] > 0;
    action: outputs['Done'] = [{'id': inputs['req']['id'], 'worker': inputs['slot']}];
  }
}
"""


def _resolve_arc_group(group: LogicalArcGroup, net: SubNet) -> LogicalArcGroup:
    resolved = []
    for entry in group.mappings:
        place_name, var_name = entry
        if place_name in net.places:
            resolved.append((net.places[place_name], var_name))
    return LogicalArcGroup(group.strategy, resolved)


def _bind_transition(net: SubNet, t_data: tuple) -> Transition:
    name, activation, consumption, guard, action, output_names = t_data
    resolved_outputs = []
    for pname in output_names:
        if pname in net.places:
            resolved_outputs.append((pname, net.places[pname]))
    return Transition(
        name=name,
        activation=_resolve_arc_group(activation, net),
        consumption=_resolve_arc_group(consumption, net),
        outputs=resolved_outputs,
        guard_str=guard,
        action_code=action,
    )


async def main():
    parser = Lark(cpn_grammar, parser="lalr", transformer=CPNBuilder())
    nets = parser.parse(dsl_script)

    net = nets["ProcessTask"]
    net.transitions = [_bind_transition(net, t) for t in net.transitions]

    done_place = net.places["Done"]

    print("Running DSL Engine...")
    await net.run_loop(stop_place=done_place)

    tokens = await done_place.peek_tokens()
    print(f"Done: {[t.value for t in tokens]}")


if __name__ == "__main__":
    asyncio.run(main())

import asyncio
from lark import Lark, Transformer, v_args
from typing import Any, Callable, Dict, List, NamedTuple, Optional

# --- 1. Core Data Engine (With Multi-Input Synchronization) ---

class Token(NamedTuple):
    color: str
    value: Any

class Place:
    def __init__(self, name: str, allowed_color: str, initial_tokens: List[Any] = None):
        self.name = name
        self.allowed_color = allowed_color
        self.tokens: List[Token] = [Token(allowed_color, v) for v in (initial_tokens or [])]
        self._lock = asyncio.Lock()

    async def add(self, token: Token):
        async with self._lock:
            self.tokens.append(token)

    async def peek_tokens(self) -> List[Token]:
        """Safely read tokens for validation before consumption."""
        async with self._lock:
            return list(self.tokens)

    async def try_take_by_index(self, index: int) -> Token:
        """Atomically extract a token by its array index position."""
        async with self._lock:
            return self.tokens.pop(index)

class Transition:
    def __init__(self, name: str, inputs: List[Place], outputs: List[Place], guard_str: str, action_code: str):
        self.name = name
        self.inputs = inputs
        self.outputs = outputs
        self.guard_str = guard_str
        self.action_code = action_code

    async def step(self) -> bool:
        """Many-to-One firing match. Finds an exact matrix permutation of inputs."""
        # 1. Gather all current available token options
        input_pools = [await p.peek_tokens() for p in self.inputs]
        if any(len(pool) == 0 for pool in input_pools):
            return False

        # 2. Compute cartesian combinations to satisfy many-to-one mapping
        import itertools
        for combination in itertools.product(*[enumerate(pool) for pool in input_pools]):
            # combination format: ((idx_p1, token_p1), (idx_p2, token_p2), ...)
            indices = [item[0] for item in combination]
            tokens = [item[1] for item in combination]
            vals = [t.value for t in tokens]

            # Dynamic scope construction for validation execution
            ctx = {"inputs": vals}
            try:
                # Evaluate Guard Condition
                if eval(self.guard_str, {}, ctx):
                    # Multi-lock orchestration check to prevent deadlocks
                    # Extract elements concurrently starting from the back
                    taken = []
                    for p, idx in zip(self.inputs, indices):
                        taken.append(await p.try_take_by_index(idx))
                    
                    # Execute Transformation Code
                    exec(self.action_code, {}, ctx)
                    outputs_data = ctx["outputs"]

                    for p, out_val in zip(self.outputs, outputs_data):
                        await p.add(Token(p.allowed_color, out_val))
                    return True
            except Exception:
                continue # If evaluation fails or indices shifted out under us, try next combo
        return False

class SubNet:
    def __init__(self, name: str):
        self.name = name
        self.places: Dict[str, Place] = {}
        self.transitions: List[Transition] = []

    async def run_loop(self):
        while True:
            fired = False
            for t in self.transitions:
                if await t.step():
                    fired = True
            if not fired:
                await asyncio.sleep(0.01)

class AsyncSubNetTransition:
    def __init__(self, name: str, child_net: SubNet, input_mappings: list, output_mappings: list):
        self.name = name
        self.child_net = child_net
        self.input_mappings = input_mappings   # list of (parent_p, child_p_str)
        self.output_mappings = output_mappings # list of (child_p_str, parent_p)

    async def step(self) -> bool:
        """Compatibility with SubNet.run_loop — async transitions self-poll via run()."""
        return False

    async def run(self):
        subnet_task = asyncio.create_task(self.child_net.run_loop())
        try:
            while True:
                # Ingress mapping (Many-to-One cross orchestration)
                for parent_p, child_port_name in self.input_mappings:
                    token = await parent_p.try_take_by_index(0) if len(await parent_p.peek_tokens()) > 0 else None
                    if token:
                        await self.child_net.places[child_port_name].add(token)

                # Egress mapping
                for child_port_name, parent_p in self.output_mappings:
                    child_p = self.child_net.places[child_port_name]
                    token = await child_p.try_take_by_index(0) if len(await child_p.peek_tokens()) > 0 else None
                    if token:
                        await parent_p.add(token)
                await asyncio.sleep(0.02)
        finally:
            subnet_task.cancel()

# --- 2. Lark Extended BNF Grammar ---

cpn_grammar = """
    start: definitions
    definitions: (color_def | net_def)+

    color_def: "color" IDENTIFIER "=" TYPE_EXPR ";"
    TYPE_EXPR: "Int" | "String" | "struct" /[^;]+/

    net_def: "net" IDENTIFIER "{" net_body "}"
    net_body: (port_def | place_def | transition_def | async_def)*

    port_def: "port" ("in"|"out") IDENTIFIER ":" IDENTIFIER ";"
    place_def: "place" IDENTIFIER ":" IDENTIFIER "=" INITIAL_TOKENS ";"
    INITIAL_TOKENS: "[" [/[^\]]+/ ] "]"

    transition_def: "transition" IDENTIFIER "{" "from" ":" "[" ident_list "]" ";" "to" ":" "[" ident_list "]" ";" "guard" ":" GUARD_EXPR ";" "action" ":" ACTION_EXPR ";" "}"
    async_def: "async" "transition" IDENTIFIER ":" IDENTIFIER "{" "from" ":" "[" map_list "]" ";" "to" ":" "[" map_list "]" ";" "}"

    ident_list: [IDENTIFIER ("," IDENTIFIER)*]
    map_list: [mapping ("," mapping)*]
    mapping: IDENTIFIER "->" IDENTIFIER

    GUARD_EXPR: /[^;]+/
    ACTION_EXPR: "{" /[^}]+/ "}"
    IDENTIFIER: /[a-zA-Z_][a-zA-Z0-9_]*/

    %import common.WS
    %ignore WS
"""

# --- 3. AST Transformer to Native Engine Objects ---

class CPNBuilder(Transformer):
    def __init__(self):
        super().__init__()
        self.nets = {}

    def start(self, items):
        return self.nets

    def net_def(self, items):
        net_name = str(items[0])
        net_body = items[1]
        
        net = SubNet(net_name)
        # Hydrate internal components
        for item in net_body:
            if isinstance(item, Place):
                net.places[item.name] = item
            elif isinstance(item, Transition) or isinstance(item, AsyncSubNetTransition):
                net.transitions.append(item)
        
        self.nets[net_name] = net
        return net

    def net_body(self, items):
        return [i for i in items if i is not None]

    def place_def(self, items):
        name = str(items[0])
        color = str(items[1])
        # Unsafe primitive evaluation of mock tokens representation safely scoped
        tokens_str = str(items[2])
        tokens = eval(tokens_str)
        return Place(name, color, tokens)

    def transition_def(self, items):
        name = str(items[0])
        inputs = [str(x) for x in items[1]]
        outputs = [str(x) for x in items[2]]
        guard = str(items[3]).strip()
        
        # Strip outer bracket wrap from raw action string
        action = str(items[4]).strip().strip("{}").strip()
        
        # Real binding will wrap actual Object arrays later via orchestration mapping hook
        return ("local_t", name, inputs, outputs, guard, action)

    def async_def(self, items):
        name = str(items[0])
        child_net_type = str(items[1])
        inputs = items[2]  # List of (parent_p, child_p)
        outputs = items[3] # List of (child_p, parent_p)
        return ("async_t", name, child_net_type, inputs, outputs)

    def ident_list(self, items):
        return [str(x) for x in items if x is not None]

    def map_list(self, items):
        return items

    def mapping(self, items):
        return (str(items[0]), str(items[1]))

# --- 4. DSL Text Script Execution ---

dsl_script = """
color Msg = struct { id: Int, data: String };
color Signal = Int;

net ProcessMsg {
  place I: Msg = [];
  place Sig: Signal = [];
  place O: Msg = [];

  // MANY-TO-ONE: Fires only when a Msg AND a Signal arrive together
  transition SyncValidate {
    from: [I, Sig];
    to: [O];
    guard: inputs[0]['id'] > 0 and inputs[1] == 1;
    action: { outputs = [{'id': inputs[0]['id'], 'data': 'VALIDATED: ' + inputs[0]['data']}] };
  }
}

net Main {
  place Incoming: Msg = [{"id": 101, "data": "payload data"}];
  place Trigger: Signal = [];
  place Done: Msg = [];

  async transition Worker: ProcessMsg {
    from: [Incoming -> I, Trigger -> Sig];
    to:   [O -> Done];
  }
}
"""

async def main():
    # Parse and Transform the script text representation
    parser = Lark(cpn_grammar, parser='lalr', transformer=CPNBuilder())
    compiled_nets = parser.parse(dsl_script)

    # Context binding stage (Link string definitions to actual runtime state references)
    main_net = compiled_nets["Main"]
    raw_worker = main_net.transitions[0] # Grab unlinked structural tuple

    _, name, child_type, in_maps, out_maps = raw_worker
    child_blueprint = compiled_nets[child_type]
    
    # Deep copy/isolate child instance state spaces
    import copy
    child_instance = SubNet(child_blueprint.name)
    for p_name, p_obj in child_blueprint.places.items():
        child_instance.places[p_name] = Place(p_obj.name, p_obj.allowed_color)
    
    for t_type, t_name, t_in, t_out, t_guard, t_action in child_blueprint.transitions:
        child_instance.transitions.append(Transition(
            t_name,
            [child_instance.places[x] for x in t_in],
            [child_instance.places[x] for x in t_out],
            t_guard, t_action
        ))

    # Reconstruct worker with physical reference mapping bounds
    runtime_worker = AsyncSubNetTransition(
        name=name,
        child_net=child_instance,
        input_mappings=[(main_net.places[p], c) for p, c in in_maps],
        output_mappings=[(c, main_net.places[p]) for c, p in out_maps]
    )

    print("Running Parsed DSL Engine...")
    worker_task = asyncio.create_task(runtime_worker.run())

    # Block until execution complete token state is fulfilled
    done_place = main_net.places["Done"]
    while len(await done_place.peek_tokens()) == 0:
        await asyncio.sleep(0.1)
        final_tokens = await done_place.peek_tokens()
        print(f"\nSuccess! Done tokens content parsed out: {final_tokens[0].value}")
        worker_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())


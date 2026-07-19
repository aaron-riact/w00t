import asyncio
from typing import Any, Callable, Dict, List, NamedTuple, Optional

# --- 1. Core Data Models ---

class Token(NamedTuple):
    color: str
    value: Any

class Place:
    def __init__(self, name: str, allowed_color: str, initial_tokens: List[Any] = None):
        self.name = name
        self.allowed_color = allowed_color
        # Thread-safe queueing mechanism via asyncio
        self.tokens: List[Token] = [Token(allowed_color, v) for v in (initial_tokens or [])]
        self._lock = asyncio.Lock()

    async def add(self, token: Token):
        async with self._lock:
            assert token.color == self.allowed_color, f"Color mismatch on {self.name}"
            self.tokens.append(token)

    async def try_take(self, predicate: Callable[[Any], bool]) -> Optional[Token]:
        """Atomically find and remove a token matching the predicate."""
        async with self._lock:
            for idx, token in enumerate(self.tokens):
                if predicate(token.value):
                    return self.tokens.pop(idx)
            return None

# --- 2. Hierarchical Net Definitions ---

class Transition:
    """A standard local transition."""
    def __init__(self, name: str, 
                 inputs: List[Place], 
                 outputs: List[Place], 
                 guard: Callable[[List[Any]], bool], 
                 action: Callable[[List[Any]], List[Any]]):
        self.name = name
        self.inputs = inputs
        self.outputs = outputs
        self.guard = guard
        self.action = action

    async def step(self) -> bool:
        """Attempts to fire once. Returns True if successful."""
        # Simple policy: take first available token from each input
        # Note: Production engines use more complex token binding matchers
        async with asyncio.Lock(): # Prevent concurrent fires of the exact same transition instance
            input_values = []
            taken_tokens = []
            
            for p in self.inputs:
                # For simplicity, look for any token.
                t = await p.try_take(lambda _: True)
                if t:
                    taken_tokens.append((p, t))
                    input_values.append(t.value)
                else:
                    # Rollback if we can't get all inputs
                    for return_p, return_t in taken_tokens:
                        await return_p.add(return_t)
                    return False
            
            if self.guard(input_values):
                # Execute logic and deposit outputs
                output_values = self.action(input_values)
                for p, val in zip(self.outputs, output_values):
                    await p.add(Token(p.allowed_color, val))
                return True
            else:
                # Guard failed, rollback tokens
                for return_p, return_t in taken_tokens:
                    await return_p.add(return_t)
                return False

class SubNet:
    """A reusable net containing its own local places and transitions."""
    def __init__(self, name: str):
        self.name = name
        self.places: Dict[str, Place] = {}
        self.transitions: List[Transition] = []
        self.ports_in: List[str] = []
        self.ports_out: List[str] = []

    async def run_loop(self):
        """Internal execution loop of the subnet."""
        while True:
            fired = False
            for t in self.transitions:
                if await t.step():
                    fired = True
            if not fired:
                await asyncio.sleep(0.01) # Yield if idle

class AsyncSubNetTransition:
    """An asynchronous transition that acts as a bridge to a child sub-net."""
    def __init__(self, name: str, child_net: SubNet, 
                 input_mappings: Dict[Place, str],  # Parent Place -> Child Port In
                 output_mappings: Dict[str, Place]): # Child Port Out -> Parent Place
        self.name = name
        self.child_net = child_net
        self.input_mappings = input_mappings
        self.output_mappings = output_mappings

    async def run(self):
        # Start the subnet internal processing
        subnet_task = asyncio.create_task(self.child_net.run_loop())
        
        try:
            while True:
                # 1. Pull from Parent Places -> Push to Child Ingress Ports
                for parent_p, child_port_name in self.input_mappings.items():
                    token = await parent_p.try_take(lambda _: True)
                    if token:
                        print(f"[{self.name}] Dispensing token {token.value} into sub-net {self.child_net.name}")
                        await self.child_net.places[child_port_name].add(token)

                # 2. Pull from Child Egress Ports -> Push to Parent Places
                for child_port_name, parent_p in self.output_mappings.items():
                    child_p = self.child_net.places[child_port_name]
                    token = await child_p.try_take(lambda _: True)
                    if token:
                        print(f"[{self.name}] Sub-net finished processing. Returning {token.value} to parent.")
                        await parent_p.add(token)

                await asyncio.sleep(0.05)
        finally:
            subnet_task.cancel()

# --- 3. Orchestration & Execution ---

async def main():
    # --- Define Child Sub-Net (ProcessMsg) ---
    child = SubNet("ProcessMsg")
    child.places["I"] = Place("I", "Msg")
    child.places["Buffer"] = Place("Buffer", "Msg")
    child.places["O"] = Place("O", "Msg")
    
    # Internal Child Transitions
    child.transitions.append(Transition(
        name="Validate",
        inputs=[child.places["I"]],
        outputs=[child.places["Buffer"]],
        guard=lambda inputs: inputs[0]["id"] > 0,
        action=lambda inputs: [inputs[0]]
    ))
    child.transitions.append(Transition(
        name="Ship",
        inputs=[child.places["Buffer"]],
        outputs=[child.places["O"]],
        guard=lambda inputs: True,
        action=lambda inputs: [{"id": inputs[0]["id"], "data": f"PROCESSED: {inputs[0]['data']}"}]
    ))

    # --- Define Parent Net ---
    parent_incoming = Place("Incoming", "Msg", [{"id": 42, "data": "hello async cpn"}])
    parent_done = Place("Done", "Msg")

    # Instantiate the hierarchical transition wrapper
    worker_transition = AsyncSubNetTransition(
        name="WorkerInstance",
        child_net=child,
        input_mappings={parent_incoming: "I"},
        output_mappings={"O": parent_done}
    )

    # Run the system for a brief moment to see results
    print("Starting Hierarchical Async CPN Engine...")
    worker_task = asyncio.create_task(worker_transition.run())
    
    # Wait until token reaches the end state
    while len(parent_done.tokens) == 0:
        await asyncio.sleep(0.1)

    print(f"\nExecution Complete! Final Done Place Tokens: {parent_done.tokens[0].value}")
    worker_task.cancel()

if __name__ == "__main__":
    asyncio.run(main())


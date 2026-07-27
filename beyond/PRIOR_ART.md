# Prior art: rule-based control of Petri-net state

A Petri net constrains what **can** happen (token flow, arc structure). Choosing what **should** happen next requires a policy on top. Here are three families of prior art, each proposing a different answer to "what decides?"

---

## Production rule systems (CLIPS, OPS5, Drools)

The closest analogue.

| Rule system | This codebase |
|---|---|
| Working memory (facts) | Tokens on places |
| Production rules (if LHS then RHS) | Transitions with guard functions |
| Conflict resolution (which rule to fire) | Scheduler (`FirstAvailable` etc.) |
| RHS actions (modify, add, retract facts) | Consume/produce tokens |

**Key idea — RETE algorithm.** RETE incrementally tracks which rule LHSs match working memory as facts change, rather than re-scanning every rule on every cycle. This is exactly what `enabled_transitions` does: it re-computes all bindings for all transitions from scratch each tick. A RETE-style index (or a simpler dirty-bit cache) could skip transitions whose input places haven't changed.

**Relevance:** The condition DSL (`?semipart`, `!holding`, etc.) is a tiny pattern-matching language on token state — i.e., a RETE node for a single rule. A full rules engine would generalise this to arbitrary patterns across the net.

---

## Mode automata (Stateflow, SCADE, Harel Statecharts)

State hierarchy as a state-space filter.

- **State hierarchy** limits which transitions are relevant at any given moment. While in mode "machining", only machining-related rules are evaluated.
- **Orthogonal regions** model concurrent subsystems without cross-talk.
- **History states** remember the last active sub-mode when re-entering a region.

**Relevance:** The net structure already acts as mode hierarchy — `machine_v1` having content puts you in "V1 needs handling", station having capacity 1 enforces mutual exclusion. Your comment "the net structure IS the mode hierarchy" captures this exactly. The remaining problem is expressing fine-grained gates within a mode — which is what the condition DSL (or rules engine) addresses.

---

## Reference nets (RENEW — Java-based Reference Net Workshop)

Tokens that reference other nets.

- A token can carry a reference to a subnet. The referenced subnet's state is readable but not consumable by the parent net's transitions.
- Enables modularity: a "vise" token references the vise's internal state net. The parent transition inspects it without consuming the vise token.

**Relevance:** `?place.role` and `?!place.role` were a poor man's reference-net inspection — peeking at a token's parts on a remote place without consuming it. Reference nets make this a first-class operation with formal semantics.

---

## Summary

| Approach | State space | Decision | Expressed in |
|---|---|---|---|
| Conditions (current) | Net structure | Per-transition DSL strings | YAML |
| Production rules | Net structure | Global RETE | Rule file |
| Mode automata | Hierarchical modes | Per-mode transitions | Statechart |
| Reference nets | Token references | Guard reads sub-nets | Net structure |

None is strictly better — they make different tradeoffs between expressive power, tooling, and formal tractability.

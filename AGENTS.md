# Principles

> Design principles — *why* the code has the shape it is — live in
> `PRINCIPLES.md`. This file is the *change discipline*: every change
> must satisfy all three:

## 1. Conceptually correct

Does the code match the mental model?  If a token is "evidence of
presence in a place" then it cannot be in two places at once.  If a
merge is a read-only view of its inputs then `Place.add`/`Place.remove`
must be its sole maintainer — no separate rebuild.  If tokens age then
they are not frozen; mutate in place.

The model drives the code, not the other way around.  When the code
contradicts the model you have a bug, not a clever optimisation.

## 2. Simple

Solve the problem, not the meta-problem.  Don't guess about future
needs.  Avoid:
- Caches, indices, or derived state that duplicates a single source of
  truth.
- Hooks, callbacks, or indirection that could be replaced by a direct
  call.
- Sorting or scanning when insertion-order is already correct.
- "Just in case" abstractions, parameters, or branches.

Prefer the change that removes code.

## 3. Fast within reason

O(n) is fine when n is hundreds.  Don't add complexity for constant
factors that don't matter.  Do avoid:
- Accidental O(n²) in hot paths (e.g., scanning all places to resolve
  one place's tokens).
- Allocating new objects when mutating the existing one works (e.g.,
  `aged_by`).
- Rebuilding derived state when incremental updates are simpler and
  equally fast.

## If in doubt

Ask.  But if you've read this far, the default answer is: *make the
smallest change that matches the model, remove anything that doesn't
earn its keep, and don't add machinery until a concrete use case
proves it necessary.*

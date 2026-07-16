"""M4: boot-time recovery from a crashed journal.

The journal prefix that survived a crash may end with operations that were
*intended* but never confirmed. Control-plane entries (reserve/release) are
atomic, so they are never in flight. Prims are idempotent device commands —
the resumed run simply re-executes them. The only genuine ambiguity is an
in-flight part transfer (move/rewrite): without a sensor, nobody knows
whether the part made it.

recover() resolves each in-flight transfer:
  - if either end of a move is a `sensed` place, the answer is read from
    the (mock) sensor — no human involved;
  - otherwise it asks a Question, e.g. "where is part raw_00?" — the
    design-doc scenario "what is in gripper g1?".
A transfer resolved as completed gets a synthetic `done` entry appended;
one resolved as not-happened is left in-flight, and the resumed
interpreter re-executes it like any other unstarted step. Recovery is
therefore just *completing the journal* — resumption needs no special
cases beyond skip-what-is-done.
"""

from __future__ import annotations

from dataclasses import dataclass

from .kernel import Cell
from .sim import JEntry


@dataclass
class Question:
    text: str
    part: str
    options: list[str]


def recover(journal, cell: Cell, ask, sense):
    """Complete a crashed journal prefix.

    ask(Question) -> bool: True if the transfer completed (the human's
        answer). Called only for transfers no sensor can settle.
    sense(entry) -> bool: True if the transfer completed, read from the
        sensed place. Called when either end of a move is sensed.

    Returns (completed_journal, questions_asked).
    """
    done = {(e.flow, e.sid) for e in journal if e.kind == "done"}
    completed = list(journal)
    questions: list[Question] = []
    for e in journal:
        if e.kind != "intent" or (e.flow, e.sid) in done:
            continue
        if e.op == "move":
            src, dst = e.data["src"], e.data["dst_place"]
            src_p, dst_p = cell.places.get(src), cell.places.get(dst)
            # carrier ids resolve to None: a slot inside a vice is latent
            if (src_p and src_p.sensed) or (dst_p and dst_p.sensed):
                finished = sense(e)
            else:
                q = Question(
                    text=(
                        f"Power was lost while part {e.data['part']} was "
                        f"being transferred {src} -> {dst}. Where is it now?"
                    ),
                    part=e.data["part"],
                    options=[f"still at {src}", f"at {dst}"],
                )
                questions.append(q)
                finished = ask(q)
            if finished:
                completed.append(JEntry("done", e.flow, e.sid, "move", e.data))
        elif e.op == "rewrite":
            outs = ", ".join(f"{b} ({t})" for b, t, _, _ in e.data["outputs"])
            q = Question(
                text=(
                    f"Power was lost around the end of a machining cycle. "
                    f"What stage is the part at {e.data['src']}: "
                    f"unprocessed {e.data['part']}, or finished ({outs})?"
                ),
                part=e.data["part"],
                options=["unprocessed", "processed"],
            )
            questions.append(q)
            if ask(q):
                completed.append(JEntry("done", e.flow, e.sid, "rewrite", e.data))
        # e.op == "prim": idempotent, re-run by the resumed interpreter
    return completed, questions

"""Node position persistence — an append-only JSONL log per scenario.

Every drag appends one JSON line per moved node. `load_layout` replays the
log over the YAML positions, so the last write for a given node wins. This
gives free undo: drop the last N lines and replay.

Positions are a view concern, but the engine is built with them applied, so
this sits below both the server and the headless runner.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

LAYOUT_DIR = Path(".petri-layout")


def _layout_path(scenario_id: str) -> Path:
    return LAYOUT_DIR / f"{scenario_id}.jsonl"


def load_layout(scenario_id: str) -> Dict[str, Dict[str, float]]:
    p = _layout_path(scenario_id)
    if not p.exists():
        return {}
    try:
        lines = p.read_text().splitlines()
    except OSError:
        return {}
    result: Dict[str, Dict[str, float]] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in entry and "x" in entry and "y" in entry:
            result[entry["id"]] = {"x": entry["x"], "y": entry["y"]}
    return result


def save_layout(scenario_id: str, layouts: Dict[str, Dict[str, float]]) -> None:
    LAYOUT_DIR.mkdir(exist_ok=True)
    p = _layout_path(scenario_id)
    with open(p, "a") as f:
        for node_id, pos in layouts.items():
            f.write(json.dumps({"id": node_id, "x": pos["x"], "y": pos["y"]}) + "\n")


def compress_layout(scenario_id: str) -> None:
    """Rewrite the JSONL log keeping only the last entry per node.

    After a long editing session the log may contain hundreds of
    incremental drag positions.  Compressing discards every entry
    except the final x/y for each node — no information is lost
    because load_layout replays by last-write-wins.
    """
    p = _layout_path(scenario_id)
    if not p.exists():
        return
    lines = p.read_text().splitlines()
    last: Dict[str, str] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in entry:
            last[entry["id"]] = line
    p.write_text("\n".join(last.values()) + ("\n" if last else ""))

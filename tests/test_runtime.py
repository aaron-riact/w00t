"""The runtime must stay transport-free.

`petri.runtime` is the layer both harnesses sit on: the FastAPI app and the
headless runner. If a web import creeps back into it the split has silently
undone itself, so assert the absence directly rather than trusting review.
"""
from __future__ import annotations

import ast
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent / "petri" / "runtime.py"

WEB_PACKAGES = {"fastapi", "starlette", "sse_starlette", "pydantic", "uvicorn"}


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_runtime_imports_nothing_from_the_web_stack():
    assert not _imported_roots(RUNTIME) & WEB_PACKAGES


def test_runtime_is_importable_without_the_server():
    """Importing the runtime must not drag petri.server in behind it."""
    import subprocess
    import sys

    code = (
        "import sys, petri.runtime;"
        "assert 'petri.server' not in sys.modules;"
        "assert 'fastapi' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True,
                   cwd=RUNTIME.parent.parent)

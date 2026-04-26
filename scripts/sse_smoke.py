"""Live-server SSE smoke test.

Spawns uvicorn in a subprocess and verifies that `/api/stream` emits a
JSON snapshot within a short timeout. Run from repo root:

    .venv/bin/python scripts/sse_smoke.py
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "petri.server:create_app",
         "--factory", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"],
    )
    try:
        # Wait for server to be ready
        for _ in range(50):
            try:
                urllib.request.urlopen(f"{base}/api/state", timeout=0.5)
                break
            except Exception:
                time.sleep(0.1)
        else:
            print("FAIL: server did not start", file=sys.stderr)
            return 1

        req = urllib.request.Request(
            f"{base}/api/stream",
            headers={"Accept": "text/event-stream"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200, resp.status
            # Read line-by-line; the first SSE message is pushed
            # immediately after subscription.
            deadline = time.time() + 5.0
            while time.time() < deadline:
                raw = resp.fp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip()
                if line.startswith("data:"):
                    body = json.loads(line[len("data:"):].strip())
                    assert "tick" in body and body.get("scenario")
                    print("OK SSE first frame:",
                          body["scenario"], "tick=", body["tick"])
                    return 0
            print("FAIL: no data line within timeout", file=sys.stderr)
            return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())

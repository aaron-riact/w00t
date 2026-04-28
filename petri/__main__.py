"""`python -m petri` — start the web server."""
from __future__ import annotations

import argparse
import sys

import uvicorn
import yaml

from .scenarios import list_scenarios
from .server import create_app


def _describe(path) -> str:
    try:
        raw = yaml.safe_load(path.read_text()) or {}
        desc = str(raw.get("description", "") or "")
        return desc.splitlines()[0] if desc else ""
    except Exception:
        return ""


def main() -> None:
    scenarios = list_scenarios()
    options = sorted(scenarios)
    default = "machine_tending" if "machine_tending" in scenarios else options[0]
    descriptions = {sid: _describe(scenarios[sid]) for sid in options}
    epilog = "available scenarios:\n" + "\n".join(
        f"  {sid:<18} {descriptions[sid]}" for sid in options
    )
    parser = argparse.ArgumentParser(
        prog="python -m petri",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=epilog,
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--scenario", "-s", default=default,
        choices=options, metavar="ID",
        help=f"scenario to load on startup (default: {default})",
    )
    parser.add_argument(
        "--list", action="store_true",
        help="print available scenarios and exit",
    )
    parser.add_argument("--reload", action="store_true", help="dev autoreload")
    args = parser.parse_args()

    if args.list:
        for sid in options:
            print(f"{sid:<18} {descriptions[sid]}")
        sys.exit(0)

    app = create_app(scenario=args.scenario)
    print(f"\n  petri ready → http://{args.host}:{args.port}  (scenario: {args.scenario})\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

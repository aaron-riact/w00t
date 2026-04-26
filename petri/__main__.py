"""`python -m petri` — start the web server."""
from __future__ import annotations

import argparse

import uvicorn

from .scenarios import list_scenarios
from .server import create_app


def main() -> None:
    scenarios = list_scenarios()
    parser = argparse.ArgumentParser(prog="petri")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--scenario", default=next(iter(scenarios)),
        choices=list(scenarios),
        help="initial scenario to load",
    )
    parser.add_argument("--reload", action="store_true", help="dev autoreload")
    args = parser.parse_args()

    app = create_app(scenario=args.scenario)
    print(f"\n  petri ready → http://{args.host}:{args.port}\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

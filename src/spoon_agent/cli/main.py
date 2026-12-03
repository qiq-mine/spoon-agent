"""CLI entrypoint for spoon-agent."""

from __future__ import annotations

import argparse
import uvicorn

from spoon_agent import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spoon-agent", description="spoon-agent CLI")
    parser.add_argument("--version", action="version", version=f"spoon-agent {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve_parser = sub.add_parser("serve", help="Start the local FastAPI gateway")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8080)

    args = parser.parse_args(argv)
    if args.command == "serve":
        uvicorn.run("spoon_agent.gateway.app:create_app", factory=True, host=args.host, port=args.port)
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

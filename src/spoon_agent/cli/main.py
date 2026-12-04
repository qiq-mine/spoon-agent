"""CLI entrypoint for spoon-agent."""

from __future__ import annotations

import argparse
import uvicorn

from spoon_agent import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spoon-agent", description="spoon-agent CLI")
    parser.add_argument("--version", action="version", version=f"spoon-agent {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve_parser = sub.add_parser(
        "serve",
        help="Start the local FastAPI gateway (single-step linear execution)",
        description=(
            "Start the local FastAPI gateway.\n\n"
            "This entrypoint runs every task as one linear worker step. No LLM planner "
            "backend ships with spoon-agent, so DAG scheduling and task-level "
            "verification are active only when an embedder injects a planner (and a "
            "verifier) into create_app(). GET /health reports what this process "
            "actually does; do not read a terminal task status as proof of verification."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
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

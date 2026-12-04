"""CLI entrypoint for spoon-agent."""

from __future__ import annotations

import argparse
from typing import Any

import uvicorn

from spoon_agent import __version__
from spoon_agent.config import Settings, configure_sandbox, load_env_file


def build_runtime(settings: Settings) -> dict[str, Any]:
    """Planner/verifier kwargs for create_app, empty when no model is configured.

    Without an endpoint there is nothing to plan with, so the gateway must keep
    running in linear mode and say so on /health rather than pretend to plan.
    """
    configure_sandbox(
        image=settings.sandbox_image, bootstrap_tools=settings.sandbox_bootstrap_tools
    )
    endpoint = settings.endpoint()
    if endpoint is None:
        return {}

    from spoon_agent.orchestrator import (
        CodeVerifier,
        CommandPolicy,
        LLMPlanner,
        SandboxCommandRunner,
        ScenarioVerifier,
    )
    from spoon_agent.orchestrator.llm_client import HarnessLLMClient

    return {
        "planner": LLMPlanner(HarnessLLMClient(endpoint)),
        "verifier": ScenarioVerifier(
            code=CodeVerifier(
                runner=SandboxCommandRunner(),
                # The operator's allowlist is the only source of acceptance
                # commands; CodeVerifier's own default would silently ignore it.
                policy=CommandPolicy(allowed=settings.verify_commands),
                bootstrap=settings.sandbox_bootstrap_tools,
            )
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spoon-agent", description="spoon-agent CLI")
    parser.add_argument("--version", action="version", version=f"spoon-agent {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve_parser = sub.add_parser(
        "serve",
        help="Start the local FastAPI gateway (DAG planning when a model is configured)",
        description=(
            "Start the local FastAPI gateway.\n\n"
            "When BASE_URL, API_KEY and MODEL_ID are available (in the environment or "
            "in --env-file), tasks are planned into a DAG by the LLM, executed in "
            "docker sandboxes and checked with the allowlisted acceptance commands. "
            "Without model configuration the gateway runs every task as one linear "
            "worker step. GET /health reports which of the two this process actually "
            "does; do not read a terminal task status as proof of verification."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8080)
    serve_parser.add_argument(
        "--env-file",
        default=".env",
        help="dotenv file supplying BASE_URL/API_KEY/MODEL_ID (default: .env)",
    )

    args = parser.parse_args(argv)
    if args.command == "serve":
        from spoon_agent.gateway.app import create_app

        load_env_file(args.env_file)
        settings = Settings.from_env()
        runtime = build_runtime(settings)
        uvicorn.run(
            lambda: create_app(settings=settings, **runtime),
            factory=True,
            host=args.host,
            port=args.port,
        )
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

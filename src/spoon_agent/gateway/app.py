"""FastAPI gateway exposing REST + SSE endpoints for the LobeUI frontend."""

from __future__ import annotations

from fastapi import FastAPI

from spoon_agent import __version__


def create_app() -> FastAPI:
    """Create the local-first spoon-agent HTTP/SSE API application."""
    app = FastAPI(
        title="spoon-agent",
        version=__version__,
        description="SuperAgent orchestration API powered by nano-harness.",
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return app

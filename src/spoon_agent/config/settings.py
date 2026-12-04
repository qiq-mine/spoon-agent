"""Runtime settings with backend switching between local and cluster modes."""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, Field

from spoon_agent.config.profiles import DEFAULT_VERIFY_COMMANDS
from spoon_agent.observability.langfuse_hook import LangfuseTracer, TracedEventBus
from spoon_agent.state.base import EventBus, StateStore


class Settings(BaseModel):
    """Environment-driven configuration for state/event backends."""

    state_backend: Literal["sqlite", "postgres"] = "sqlite"
    event_backend: Literal["sqlite", "redis"] = "sqlite"
    db_path: str = "~/.spoon-agent/spoon_agent.db"
    workspace_root: str = "~/.spoon-agent/workspaces"
    postgres_dsn: str = ""
    redis_url: str = "redis://localhost:6379/0"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""
    max_concurrency: int = 4
    verify_commands: list[str] = Field(default_factory=lambda: list(DEFAULT_VERIFY_COMMANDS))

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            state_backend=os.environ.get("SPOON_STATE_BACKEND", "sqlite"),  # type: ignore[arg-type]
            event_backend=os.environ.get("SPOON_EVENT_BACKEND", "sqlite"),  # type: ignore[arg-type]
            db_path=os.environ.get("SPOON_DB_PATH", cls.model_fields["db_path"].default),
            workspace_root=os.environ.get(
                "SPOON_WORKSPACE_ROOT", cls.model_fields["workspace_root"].default
            ),
            postgres_dsn=os.environ.get("SPOON_POSTGRES_DSN", ""),
            redis_url=os.environ.get("SPOON_REDIS_URL", cls.model_fields["redis_url"].default),
            langfuse_public_key=os.environ.get("LANGFUSE_PUBLIC_KEY", ""),
            langfuse_secret_key=os.environ.get("LANGFUSE_SECRET_KEY", ""),
            langfuse_host=os.environ.get("LANGFUSE_HOST", ""),
            max_concurrency=int(os.environ.get("SPOON_MAX_CONCURRENCY", "4")),
            verify_commands=_split_commands(os.environ.get("SPOON_VERIFY_COMMANDS")),
        )


def _split_commands(raw: str | None) -> list[str]:
    """Parse the operator-controlled acceptance command allowlist."""
    if raw is None:
        return list(DEFAULT_VERIFY_COMMANDS)
    return [part.strip() for part in raw.split(",") if part.strip()]


async def build_state(settings: Settings) -> StateStore:
    """Instantiate and initialize the configured StateStore backend."""
    if settings.state_backend == "postgres":
        from spoon_agent.state.postgres import PostgresStateStore

        store = PostgresStateStore(settings.postgres_dsn, settings.workspace_root)
    else:
        from spoon_agent.state.sqlite import SqliteStateStore

        store = SqliteStateStore(settings.db_path, settings.workspace_root)
    await store.init()  # type: ignore[attr-defined]
    return store


async def build_bus(settings: Settings) -> EventBus:
    """Instantiate and initialize the configured EventBus backend."""
    if settings.event_backend == "redis":
        from spoon_agent.state.redis_bus import RedisEventBus

        bus: EventBus = RedisEventBus(settings.redis_url)
    else:
        from spoon_agent.state.sqlite import SqliteEventBus

        bus = SqliteEventBus(settings.db_path)
    await bus.init()  # type: ignore[attr-defined]
    return bus


def maybe_trace(bus: EventBus, settings: Settings) -> EventBus:
    """Wrap the bus with Langfuse tracing when credentials are configured."""
    tracer = LangfuseTracer(
        settings.langfuse_public_key or None,
        settings.langfuse_secret_key or None,
        settings.langfuse_host or None,
    )
    return TracedEventBus(bus, tracer) if tracer.enabled else bus

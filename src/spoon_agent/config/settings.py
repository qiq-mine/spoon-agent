"""Runtime settings with backend switching between local and cluster modes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from spoon_agent.config.profiles import (
    DEFAULT_SANDBOX_IMAGE,
    DEFAULT_VERIFY_COMMANDS,
    ModelEndpoint,
)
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
    sandbox_image: str = DEFAULT_SANDBOX_IMAGE
    # When an acceptance command's binary is missing, pip-install pytest/ruff
    # inside the task sandbox once. A failed install is a missing-tool fault,
    # never a silent pass and never a host-shell fallback.
    sandbox_bootstrap_tools: bool = True
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8080",
            "http://localhost:8080",
        ]
    )
    model_base_url: str = ""
    model_api_key: str = ""
    model_id: str = ""
    provider_id: str = "spoon"

    @classmethod
    def from_env(cls) -> Settings:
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
            sandbox_image=os.environ.get("SPOON_SANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE),
            sandbox_bootstrap_tools=_env_bool(
                os.environ.get("SPOON_SANDBOX_BOOTSTRAP_TOOLS"), default=True
            ),
            cors_origins=_split_csv(
                os.environ.get("SPOON_CORS_ORIGINS"),
                cls.model_fields["cors_origins"].default_factory(),
            ),
            model_base_url=_first_env("SPOON_MODEL_BASE_URL", "BASE_URL"),
            model_api_key=_first_env("SPOON_MODEL_API_KEY", "API_KEY"),
            model_id=_first_env("SPOON_MODEL_ID", "MODEL_ID"),
            provider_id=os.environ.get("SPOON_MODEL_PROVIDER_ID", "spoon"),
        )

    def endpoint(self) -> ModelEndpoint | None:
        """OpenAI-compatible endpoint for planner and worker model calls.

        None unless all three of base url, api key and model id are configured;
        callers must then run without an LLM rather than guess one.
        """
        if not (self.model_base_url and self.model_api_key and self.model_id):
            return None
        return ModelEndpoint(
            base_url=self.model_base_url,
            api_key=self.model_api_key,
            model=self.model_id,
            provider_id=self.provider_id,
        )


def load_env_file(env_file: str | Path | None) -> None:
    """Put KEY=VALUE pairs from a dotenv file into the environment.

    Variables already set in the process win, so real deployment config is never
    overridden by a stale file. Values are not logged or echoed.
    """
    if env_file is None:
        return
    path = Path(env_file).expanduser()
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip("'\"")


def _first_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return ""


def _env_bool(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _split_csv(raw: str | None, default: list[str]) -> list[str]:
    if raw is None:
        return list(default)
    origins = [part.strip() for part in raw.split(",") if part.strip() and part.strip() != "*"]
    return origins or list(default)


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

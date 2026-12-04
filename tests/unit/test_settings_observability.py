"""Tests for Settings backend switching, Langfuse tracing hook and eval suites."""

from __future__ import annotations

import json
from pathlib import Path

from spoon_agent.config.settings import Settings, build_bus, build_state, maybe_trace
from spoon_agent.models.domain import Event, Task
from spoon_agent.observability.langfuse_hook import LangfuseTracer, TracedEventBus
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore

EVALS_DIR = Path(__file__).resolve().parents[1] / "evals"


def test_settings_from_env_defaults(monkeypatch) -> None:
    for key in ("SPOON_STATE_BACKEND", "SPOON_EVENT_BACKEND", "SPOON_POSTGRES_DSN"):
        monkeypatch.delenv(key, raising=False)
    settings = Settings.from_env()
    assert settings.state_backend == "sqlite"
    assert settings.event_backend == "sqlite"


def test_settings_from_env_overrides(monkeypatch) -> None:
    monkeypatch.setenv("SPOON_STATE_BACKEND", "postgres")
    monkeypatch.setenv("SPOON_EVENT_BACKEND", "redis")
    monkeypatch.setenv("SPOON_POSTGRES_DSN", "postgresql://localhost/eval")
    monkeypatch.setenv("SPOON_REDIS_URL", "redis://localhost:6390/1")
    monkeypatch.setenv("SPOON_MAX_CONCURRENCY", "8")
    settings = Settings.from_env()
    assert settings.state_backend == "postgres"
    assert settings.event_backend == "redis"
    assert settings.postgres_dsn == "postgresql://localhost/eval"
    assert settings.redis_url == "redis://localhost:6390/1"
    assert settings.max_concurrency == 8


def test_settings_verify_commands_allowlist(monkeypatch) -> None:
    from spoon_agent.config.profiles import DEFAULT_VERIFY_COMMANDS

    monkeypatch.delenv("SPOON_VERIFY_COMMANDS", raising=False)
    assert Settings.from_env().verify_commands == list(DEFAULT_VERIFY_COMMANDS)

    monkeypatch.setenv("SPOON_VERIFY_COMMANDS", " make test , pytest -q ,, ")
    assert Settings.from_env().verify_commands == ["make test", "pytest -q"]

    monkeypatch.setenv("SPOON_VERIFY_COMMANDS", "")
    assert Settings.from_env().verify_commands == []


async def test_build_state_and_bus_sqlite(tmp_path: Path) -> None:
    settings = Settings(db_path=str(tmp_path / "s.db"), workspace_root=str(tmp_path / "ws"))
    state = await build_state(settings)
    bus = await build_bus(settings)
    assert isinstance(state, SqliteStateStore)
    assert isinstance(bus, SqliteEventBus)

    task = Task(goal="g")
    await state.save_task(task)
    assert (await state.get_task(task.id)) is not None

    event = await bus.publish(Event(task_id=task.id, event_type="task.started"))
    assert event.seq > 0

    await state.aclose()
    await bus.aclose()


def test_maybe_trace_passthrough_without_keys() -> None:
    settings = Settings()
    bus = object()
    assert maybe_trace(bus, settings) is bus  # type: ignore[arg-type]


def test_maybe_trace_wraps_with_keys() -> None:
    settings = Settings(langfuse_public_key="pk", langfuse_secret_key="sk")
    inner = SqliteEventBus(":memory:")
    wrapped = maybe_trace(inner, settings)
    assert isinstance(wrapped, TracedEventBus)


async def test_traced_event_bus_publishes_through(tmp_path: Path) -> None:
    inner = SqliteEventBus(db_path=tmp_path / "e.db")
    await inner.init()
    # No langfuse credentials: tracer disabled, publish must still work.
    traced = TracedEventBus(inner, LangfuseTracer())
    event = await traced.publish(Event(task_id="t1", event_type="task.started"))
    assert event.seq > 0

    # Tracer without credentials observes as a no-op (must not raise).
    tracer = LangfuseTracer()
    for etype in ("task.started", "worker.token", "step.started", "task.completed"):
        tracer.observe(Event(task_id="t1", step_id="s1", event_type=etype, payload={"text": "abcd"}))

    replayed = await _take(traced.subscribe("t1"), 1)
    assert replayed[0].event_type == "task.started"
    await inner.aclose()


async def _take(stream, n: int) -> list[Event]:
    import asyncio

    out = []
    iterator = stream.__aiter__()
    for _ in range(n):
        out.append(await asyncio.wait_for(iterator.__anext__(), 1))
    return out


def test_eval_suites_are_well_formed() -> None:
    for suite, required in (
        ("research", {"id", "prompt", "scenario", "required_sections", "min_citations"}),
        ("code", {"id", "prompt", "scenario", "verify_commands"}),
    ):
        cases = json.loads((EVALS_DIR / f"{suite}_cases.json").read_text(encoding="utf-8"))
        assert 5 <= len(cases) <= 10, f"{suite} suite should hold 5-10 cases"
        ids = set()
        for case in cases:
            assert required.issubset(case.keys()), f"{suite} case missing fields"
            assert case["id"] not in ids
            ids.add(case["id"])
            if suite == "research":
                assert case["scenario"] == "deep_research"
            else:
                assert case["scenario"] == "code_engineering"

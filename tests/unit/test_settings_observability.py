"""Tests for Settings backend switching, Langfuse tracing hook and eval suites."""

from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path
from typing import Any

import pytest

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
        tracer.observe(
            Event(task_id="t1", step_id="s1", event_type=etype, payload={"text": "abcd"})
        )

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


class FakeSpan:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.ended: dict[str, Any] | None = None

    def end(self, **kwargs: Any) -> None:
        self.ended = kwargs


class FakeTrace:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.spans: list[FakeSpan] = []
        self.events: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []

    def span(self, **kwargs: Any) -> FakeSpan:
        span = FakeSpan(**kwargs)
        self.spans.append(span)
        return span

    def event(self, **kwargs: Any) -> None:
        self.events.append(kwargs)

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)


class FakeLangfuse:
    """Keyword-only, like the langfuse 2.x client the hook is written against."""

    def __init__(self) -> None:
        self.traces: list[FakeTrace] = []
        self.flushes = 0

    def trace(self, **kwargs: Any) -> FakeTrace:
        trace = FakeTrace(**kwargs)
        self.traces.append(trace)
        return trace

    def flush(self) -> None:
        self.flushes += 1


def _tracer() -> tuple[LangfuseTracer, FakeLangfuse]:
    client = FakeLangfuse()
    return LangfuseTracer(client=client), client


def _observe(tracer: LangfuseTracer, etype: str, step_id: str | None = None, **payload: Any):
    tracer.observe(Event(task_id="t1", step_id=step_id, event_type=etype, payload=payload))


def test_the_trace_opens_on_the_first_event_and_carries_the_goal() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.created", goal="write a report", scenario="deep_research")
    _observe(tracer, "task.planning", goal="write a report")
    _observe(tracer, "task.started", scenario="deep_research")

    assert len(client.traces) == 1
    trace = client.traces[0]
    assert trace.kwargs["id"] == "t1"
    assert trace.kwargs["input"] == "write a report"
    # Planning happens before task.started; it belongs on the same trace.
    assert [s.kwargs["name"] for s in trace.spans] == ["task.planning:t1"]


def test_a_goal_seen_later_fills_in_the_trace_input() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.planning")
    assert client.traces[0].kwargs["input"] is None

    _observe(tracer, "task.started", scenario="general", goal="ship it")
    assert len(client.traces) == 1
    assert client.traces[0].updates[0]["input"] == "ship it"


def test_a_tracer_without_credentials_never_touches_the_sdk() -> None:
    tracer = LangfuseTracer()
    assert tracer.enabled is False
    for etype in ("task.created", "step.started", "step.completed", "task.completed"):
        tracer.observe(Event(task_id="t1", step_id="s1", event_type=etype, payload={"goal": "g"}))
    tracer.close()


@pytest.mark.parametrize(
    ("terminal", "payload", "level", "message"),
    [
        ("step.completed", {"title": "write"}, "DEFAULT", None),
        ("step.failed", {"error": "boom"}, "ERROR", "boom"),
        ("step.timeout", {"error": "step timed out"}, "ERROR", "step timed out"),
        ("step.cancelled", {"title": "write"}, "WARNING", None),
    ],
)
def test_every_step_terminal_event_closes_the_step_span(
    terminal: str, payload: dict[str, Any], level: str, message: str | None
) -> None:
    tracer, client = _tracer()
    _observe(tracer, "step.started", step_id="s1", title="write", role="writer")
    _observe(tracer, terminal, step_id="s1", **payload)

    ended = client.traces[0].spans[0].ended
    assert ended is not None
    assert ended["level"] == level
    assert ended["status_message"] == message


def test_worker_tokens_become_the_step_output() -> None:
    tracer, client = _tracer()
    _observe(tracer, "step.started", step_id="s1", title="t")
    _observe(tracer, "worker.token", step_id="s1", text="Hello ")
    _observe(tracer, "worker.token", step_id="s1", text="world")
    _observe(tracer, "step.completed", step_id="s1", title="t")

    ended = client.traces[0].spans[0].ended
    assert ended is not None and ended["output"] == "Hello world"


def test_reported_token_usage_is_aggregated_on_the_trace() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.started", goal="g")
    _observe(tracer, "worker.usage", step_id="s1", input_tokens=3, output_tokens=4)
    _observe(tracer, "worker.usage", step_id="s1", input_tokens=1, output_tokens="NaN")
    _observe(tracer, "task.completed", summary="ok")

    assert client.traces[0].updates[-1]["metadata"] == {
        "status": "task.completed",
        "tokens": {"input": 4, "output": 4},
    }


def test_instantaneous_events_do_not_open_spans() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.started", goal="g")
    _observe(tracer, "artifact.created", step_id="s1", name="report.md")
    _observe(tracer, "hitl.requested", step_id="s1", tool="shell")

    trace = client.traces[0]
    assert [e["name"] for e in trace.events] == ["artifact.created", "hitl.requested"]
    assert trace.spans == []


def test_a_terminal_task_event_closes_orphan_spans_and_flushes() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.started", goal="g")
    _observe(tracer, "step.started", step_id="s1", title="t")
    _observe(tracer, "task.verifying")
    _observe(tracer, "task.cancelled", error="gateway shutting down")

    trace = client.traces[0]
    ended = {s.kwargs["name"]: s.ended for s in trace.spans}
    assert set(ended) == {"step.started:t", "task.verifying:t1"}
    assert all(e is not None and e["level"] == "WARNING" for e in ended.values())
    assert trace.updates[-1]["metadata"] == {"status": "task.cancelled"}
    assert trace.updates[-1]["output"] == "gateway shutting down"
    assert client.flushes == 1
    # A cancelled task used to leave its spans referenced forever.
    assert tracer._spans == {} and tracer._traces == {}


def test_task_completed_records_the_summary_and_flushes_once() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.started", goal="g")
    _observe(tracer, "task.completed", summary="all done")

    assert client.traces[0].updates[-1]["output"] == "all done"
    assert client.flushes == 1


def test_close_ends_open_spans_and_flushes() -> None:
    tracer, client = _tracer()
    _observe(tracer, "task.started", goal="g")
    _observe(tracer, "step.started", step_id="s1", title="t")

    tracer.close()
    ended = client.traces[0].spans[0].ended
    assert ended is not None
    assert ended["level"] == "WARNING"
    assert ended["status_message"] == "closed by gateway shutdown"
    assert client.flushes == 1

    tracer.close()
    assert client.flushes == 2


def test_the_hook_matches_the_pinned_langfuse_2_api() -> None:
    """langfuse 3.x replaced trace()/span() with start_observation(); because
    every SDK call is guarded, that drift would look like working tracing with
    an empty dashboard instead of an error."""
    langfuse = pytest.importorskip("langfuse")
    assert int(importlib.metadata.version("langfuse").split(".")[0]) == 2

    client = langfuse.Langfuse(
        public_key="pk", secret_key="sk", host="http://127.0.0.1:1", enabled=False
    )
    tracer = LangfuseTracer(client=client)
    _observe(tracer, "task.created", goal="g", scenario="general")
    _observe(tracer, "step.started", step_id="s1", title="t", role="coder")
    # observe() swallows SDK errors, so check the real client really returned
    # the objects the hook then calls span()/end()/event() on.
    assert len(tracer._spans) == 1

    _observe(tracer, "worker.token", step_id="s1", text="hi")
    _observe(tracer, "artifact.created", step_id="s1", name="a.md")
    _observe(tracer, "step.completed", step_id="s1", title="t")
    _observe(tracer, "task.completed", summary="ok")
    assert tracer._traces == {}
    tracer.close()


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

"""Integration tests for gateway runner bookkeeping: crashes, leaks, shutdown."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from spoon_agent.config.profiles import WorkerProfile
from spoon_agent.gateway.app import create_app
from spoon_agent.models.domain import Event, Step, Task, TaskStatus
from spoon_agent.observability.langfuse_hook import LangfuseTracer, TracedEventBus
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore


class BlockingWorker:
    """Never finishes, so the task is still in flight when the gateway stops."""

    async def run_step(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> AsyncIterator[Event]:
        await asyncio.sleep(30)
        yield Event(task_id=task.id, step_id=step.id, event_type="worker.token", payload={})


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


async def _event_types(bus: SqliteEventBus, task_id: str) -> list[str]:
    cursor = await bus.db.execute(
        "SELECT event_type FROM events WHERE task_id = ? ORDER BY seq", (task_id,)
    )
    return [row["event_type"] for row in await cursor.fetchall()]


async def _run_with_crashing_runner(deps, crash_after: TaskStatus | None) -> tuple[str, str]:
    state, bus = deps

    class CrashingRunner:
        async def run(self, task: Task) -> TaskStatus:
            if crash_after is not None:
                task.status = crash_after
                await state.save_task(task)
            raise RuntimeError("runner exploded")

    app = create_app(state=state, bus=bus, worker=BlockingWorker())
    async with app.router.lifespan_context(app):
        app.state.runner = CrashingRunner()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "g"})).json()["id"]
            for _ in range(200):
                stored = await state.get_task(task_id)
                if stored is not None and stored.status in (
                    TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED
                ):
                    break
                await asyncio.sleep(0.01)
            # The crash handler runs as its own task; let its publish land.
            await asyncio.sleep(0.05)
            stored = await state.get_task(task_id)
            return task_id, str(stored.status)


async def test_crash_after_a_terminal_status_publishes_no_second_task_failed(deps) -> None:
    state, bus = deps
    task_id, status = await _run_with_crashing_runner(deps, TaskStatus.COMPLETED)

    assert status == "completed"
    assert "task.failed" not in await _event_types(bus, task_id)


async def test_crash_before_a_terminal_status_publishes_exactly_one_task_failed(deps) -> None:
    state, bus = deps
    task_id, status = await _run_with_crashing_runner(deps, None)

    assert status == "failed"
    assert (await _event_types(bus, task_id)).count("task.failed") == 1


async def test_finished_runners_are_removed_from_the_registry(deps) -> None:
    from .test_task_flow import FakeWorker, wait_for_status

    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=1))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = (await client.post("/api/tasks", json={"goal": "one"})).json()["id"]
            await wait_for_status(client, first, {"completed", "failed"})
            for _ in range(200):
                if not app.state.runners:
                    break
                await asyncio.sleep(0.01)
            assert app.state.runners == {}

            second = (await client.post("/api/tasks", json={"goal": "two"})).json()["id"]
            await wait_for_status(client, second, {"completed", "failed"})


async def test_shutdown_cancels_tasks_that_are_still_running(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=BlockingWorker())

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "slow"})).json()["id"]
            for _ in range(200):
                if app.state.runners:
                    break
                await asyncio.sleep(0.01)
            assert task_id in app.state.runners

    stored = await state.get_task(task_id)
    assert stored is not None and stored.status == TaskStatus.CANCELLED
    assert "task.cancelled" in await _event_types(bus, task_id)
    assert app.state.runners == {}


class _FakeSpan:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.ended: dict[str, Any] | None = None

    def end(self, **kwargs: Any) -> None:
        self.ended = kwargs


class _FakeTrace:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.spans: list[_FakeSpan] = []
        self.updates: list[dict[str, Any]] = []

    def span(self, **kwargs: Any) -> _FakeSpan:
        span = _FakeSpan(**kwargs)
        self.spans.append(span)
        return span

    def event(self, **kwargs: Any) -> None:
        pass

    def update(self, **kwargs: Any) -> None:
        self.updates.append(kwargs)


class _FakeLangfuse:
    def __init__(self) -> None:
        self.traces: list[_FakeTrace] = []
        self.flushes = 0

    def trace(self, **kwargs: Any) -> _FakeTrace:
        trace = _FakeTrace(**kwargs)
        self.traces.append(trace)
        return trace

    def flush(self) -> None:
        self.flushes += 1


class _SpyTracer(LangfuseTracer):
    def __init__(self, client: Any) -> None:
        super().__init__(client=client)
        self.closes = 0

    def close(self) -> None:
        self.closes += 1
        super().close()


async def test_shutdown_ends_open_spans_and_closes_the_tracer(deps) -> None:
    state, inner = deps
    client = _FakeLangfuse()
    tracer = _SpyTracer(client)
    app = create_app(state=state, bus=TracedEventBus(inner, tracer), worker=BlockingWorker())

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            task_id = (await http.post("/api/tasks", json={"goal": "slow"})).json()["id"]
            for _ in range(200):
                if client.traces and client.traces[0].spans:
                    break
                await asyncio.sleep(0.01)
            assert task_id in app.state.runners
            # The step is genuinely in flight, so its span is still open.
            assert client.traces[0].spans[0].ended is None

    assert client.traces[0].kwargs["input"] == "slow"
    step_span = client.traces[0].spans[0]
    # The interrupted step never emitted a terminal event of its own.
    assert step_span.ended is not None and step_span.ended["level"] == "WARNING"
    assert tracer.closes == 1
    assert client.flushes >= 1

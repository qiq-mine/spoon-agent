"""Integration: the gateway returns a task's docker container at terminal state.

The scheduler unit tests pin the reclamation rules; these cover the wiring a
real gateway depends on — that `create_app` hands the reclaimer to the runner it
builds, that a task still in flight keeps its container, and that the shutdown
path reclaims tasks its cancelled runners never finished.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from spoon_agent.gateway.app import create_app
from spoon_agent.models.domain import TaskStatus
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore
from spoon_agent.worker.sandbox import SandboxReclaimer

from .test_dag_gateway import StubPlanner
from .test_runner_lifecycle import BlockingWorker
from .test_task_flow import FakeWorker, wait_for_status


class FakeBackend:
    def __init__(self) -> None:
        self.destroyed = False

    def destroy(self) -> None:
        self.destroyed = True


class RecordingFactory:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.backends: list[FakeBackend] = []

    def __call__(self, workspace_dir: str) -> FakeBackend:
        self.calls.append(workspace_dir)
        backend = FakeBackend()
        self.backends.append(backend)
        return backend


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


async def test_a_finished_task_gives_its_container_back(deps) -> None:
    state, bus = deps
    factory = RecordingFactory()
    app = create_app(
        state=state, bus=bus, worker=FakeWorker(count=2), planner=StubPlanner(),
        sandbox=SandboxReclaimer(backend_factory=factory),
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "reclaim"})).json()["id"]
            final = await wait_for_status(client, task_id, {"completed", "failed"})
            assert final["status"] == "completed"
            # task.completed is published before the container is removed.
            for _ in range(200):
                if factory.calls:
                    break
                await asyncio.sleep(0.01)

    stored = await state.get_task(task_id)
    assert stored is not None
    assert factory.calls == [stored.workspace_dir]
    assert factory.backends[0].destroyed is True


async def test_shutdown_reclaims_a_task_that_was_still_running(deps) -> None:
    state, bus = deps
    factory = RecordingFactory()
    app = create_app(
        state=state, bus=bus, worker=BlockingWorker(),
        sandbox=SandboxReclaimer(backend_factory=factory),
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "slow"})).json()["id"]
            for _ in range(200):
                if app.state.runners:
                    break
                await asyncio.sleep(0.01)
            assert task_id in app.state.runners
            # The step is genuinely in flight, so its sandbox must survive.
            assert factory.calls == []

    stored = await state.get_task(task_id)
    assert stored is not None and stored.status is TaskStatus.CANCELLED
    assert factory.calls == [stored.workspace_dir]
    assert factory.backends[0].destroyed is True


async def test_an_injected_worker_keeps_its_own_sandbox_lifecycle(deps) -> None:
    """A gateway that did not build the worker must not remove its containers."""
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=1))

    async with app.router.lifespan_context(app):
        assert app.state.sandbox is None

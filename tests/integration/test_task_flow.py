"""Integration tests: create task -> worker executes -> SSE receives task.completed."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from spoon_agent.config.profiles import WorkerProfile
from spoon_agent.gateway.app import create_app
from spoon_agent.models.domain import Event, Step, Task
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore


class FakeWorker:
    """WorkerRunner stub yielding a deterministic event sequence."""

    def __init__(self, count: int = 3, delay: float = 0.0) -> None:
        self.count = count
        self.delay = delay

    async def run_step(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> AsyncIterator[Event]:
        for i in range(self.count):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield Event(
                task_id=task.id,
                step_id=step.id,
                event_type="worker.token",
                payload={"text": f"chunk-{i}", "role": profile.role},
            )


class FailingWorker:
    async def run_step(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> AsyncIterator[Event]:
        raise RuntimeError("sandbox exploded")
        yield  # pragma: no cover


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


def parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        entry = {}
        for line in block.splitlines():
            key, _, value = line.partition(": ")
            entry[key] = value
        if "data" in entry:
            entry["data"] = json.loads(entry["data"])
        events.append(entry)
    return events


async def wait_for_status(
    client: httpx.AsyncClient, task_id: str, statuses: set[str], timeout: float = 5.0
) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        resp = await client.get(f"/api/tasks/{task_id}")
        data = resp.json()
        if data["status"] in statuses:
            return data
        await asyncio.sleep(0.05)
    raise TimeoutError(f"task {task_id} never reached {statuses}")


async def test_task_lifecycle_and_sse_stream(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/tasks", json={"goal": "say hello", "scenario": "general"}
            )
            assert resp.status_code == 201
            task_id = resp.json()["id"]

            final = await wait_for_status(client, task_id, {"completed", "failed"})
            assert final["status"] == "completed"
            assert final["plan"]["steps"][0]["status"] == "completed"

            # SSE replay of the finished task must contain the full event flow.
            events_resp = await client.get(f"/api/tasks/{task_id}/events")
            assert events_resp.headers["content-type"].startswith("text/event-stream")
            sse = parse_sse(events_resp.text)
            types = [e["event"] for e in sse]
            assert types[0] == "task.created"
            assert "task.started" in types
            assert "worker.token" in types
            assert types[-1] == "task.completed"
            assert all(e["id"].isdigit() for e in sse)
            seqs = [int(e["id"]) for e in sse]
            assert seqs == sorted(seqs)


async def test_sse_respects_last_event_id(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "g"})).json()["id"]
            await wait_for_status(client, task_id, {"completed", "failed"})

            all_events = parse_sse((await client.get(f"/api/tasks/{task_id}/events")).text)
            mid_seq = int(all_events[len(all_events) // 2]["id"])
            resumed = parse_sse(
                (
                    await client.get(
                        f"/api/tasks/{task_id}/events", headers={"Last-Event-ID": str(mid_seq)}
                    )
                ).text
            )
            assert all(int(e["id"]) > mid_seq for e in resumed)
            assert len(resumed) < len(all_events)


async def test_cancel_interrupts_running_task(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=200, delay=0.02))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "long job"})).json()["id"]
            await wait_for_status(client, task_id, {"running"})

            resp = await client.post(f"/api/tasks/{task_id}/cancel")
            assert resp.json() == {"status": "cancel_requested"}

            final = await wait_for_status(client, task_id, {"cancelled"})
            assert final["status"] == "cancelled"

            sse = parse_sse((await client.get(f"/api/tasks/{task_id}/events")).text)
            assert sse[-1]["event"] == "task.cancelled"


async def test_worker_failure_marks_task_failed(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FailingWorker())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "boom"})).json()["id"]
            final = await wait_for_status(client, task_id, {"failed"})
            assert "sandbox exploded" in json.dumps(final)

            sse = parse_sse((await client.get(f"/api/tasks/{task_id}/events")).text)
            assert sse[-1]["event"] == "task.failed"


async def test_missing_task_returns_404(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/api/tasks/nope")).status_code == 404
            assert (await client.post("/api/tasks/nope/cancel")).status_code == 404
            assert (await client.get("/api/tasks/nope/events")).status_code == 404
            health = await client.get("/health")
            assert health.json()["status"] == "ok"

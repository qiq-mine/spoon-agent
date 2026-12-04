"""Integration tests for HITL suspend/resume and artifact endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from spoon_agent.gateway.app import create_app
from spoon_agent.models.domain import Artifact
from spoon_agent.orchestrator.hitl import HitlCoordinator
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore
from spoon_agent.worker.harness_adapter import HarnessWorkerAdapter

from .test_task_flow import FakeWorker, parse_sse, wait_for_status


class InterruptingAgent:
    """Fake harness agent pausing on hitl_required mid-stream."""

    def __init__(self, **config) -> None:
        self.config = config
        self.decisions: list[dict] = []

    def cancel(self, thread_id: str) -> None:
        pass

    async def stream(self, request: dict):
        yield {"type": "token", "content": "working"}
        yield {"type": "hitl_required", "tool": "shell", "args": {"cmd": "rm -rf build"}}

    async def resume_hitl(self, thread_id: str, decisions: list[dict], **_: Any):
        self.decisions.extend(decisions)
        yield {"type": "token", "content": "finished"}


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


async def _find_request_id(bus: SqliteEventBus, task_id: str) -> str:
    cursor = await bus.db.execute(
        "SELECT payload FROM events WHERE task_id = ? AND event_type = 'hitl.requested'",
        (task_id,),
    )
    row = await cursor.fetchone()
    assert row is not None, "hitl.requested event not published"
    return json.loads(row["payload"])["request_id"]


async def test_hitl_suspend_and_approve(deps) -> None:
    state, bus = deps
    coordinator = HitlCoordinator(state, bus)
    worker = HarnessWorkerAdapter(
        state, agent_factory=InterruptingAgent, hitl_handler=coordinator.request_decision
    )
    app = create_app(state=state, bus=bus, worker=worker, coordinator=coordinator)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "risky"})).json()["id"]
            final_status = await wait_for_status(client, task_id, {"waiting_hitl"})
            assert final_status["status"] == "waiting_hitl"

            request_id = await _find_request_id(bus, task_id)

            resp = await client.post(
                f"/api/tasks/{task_id}/hitl",
                json={"request_id": request_id, "action": "approve"},
            )
            assert resp.json() == {"status": "resolved"}

            await wait_for_status(client, task_id, {"completed", "failed"})
            task = await state.get_task(task_id)
            assert task is not None and task.status == "completed"

            sse = parse_sse((await client.get(f"/api/tasks/{task_id}/events")).text)
            types = [e["event"] for e in sse]
            assert "hitl.requested" in types
            assert "hitl.resolved" in types
            resolved = next(e for e in sse if e["event"] == "hitl.resolved")
            assert resolved["data"]["payload"]["action"] == "approve"

            stored = await state.get_hitl_request(request_id)
            assert stored is not None and stored["status"] == "approve"


async def test_hitl_reject_fails_step(deps) -> None:
    state, bus = deps
    coordinator = HitlCoordinator(state, bus)
    worker = HarnessWorkerAdapter(
        state, agent_factory=InterruptingAgent, hitl_handler=coordinator.request_decision
    )
    app = create_app(state=state, bus=bus, worker=worker, coordinator=coordinator)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "risky"})).json()["id"]
            await wait_for_status(client, task_id, {"waiting_hitl"})
            request_id = await _find_request_id(bus, task_id)

            await client.post(
                f"/api/tasks/{task_id}/hitl",
                json={"request_id": request_id, "action": "reject"},
            )
            final = await wait_for_status(client, task_id, {"failed"})
            assert final["status"] == "failed"


async def test_hitl_unknown_request_and_bad_action(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "g"})).json()["id"]
            resp = await client.post(
                f"/api/tasks/{task_id}/hitl",
                json={"request_id": "hitl_nope", "action": "approve"},
            )
            assert resp.status_code == 404
            resp = await client.post(
                f"/api/tasks/{task_id}/hitl",
                json={"request_id": "hitl_nope", "action": "explode"},
            )
            assert resp.status_code == 422
            missing = await client.post(
                "/api/tasks/nope/hitl", json={"request_id": "x", "action": "approve"}
            )
            assert missing.status_code == 404


async def test_artifact_list_and_content_with_traversal_guard(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=1))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "g"})).json()["id"]
            final = await wait_for_status(client, task_id, {"completed", "failed"})
            workspace = Path(final["workspace_dir"])

            report = workspace / "report.md"
            report.write_text("# hello", encoding="utf-8")
            good = Artifact(
                task_id=task_id, name="report.md", path=str(report), mime_type="text/markdown"
            )
            escaping = workspace / ".." / ".." / "etc" / "passwd"
            evil = Artifact(task_id=task_id, name="passwd", path=str(escaping))
            other = Artifact(task_id="other_task", name="x", path=str(report))
            for a in (good, evil, other):
                await state.save_artifact(a)

            listing = (await client.get(f"/api/tasks/{task_id}/artifacts")).json()
            ids = {a["id"] for a in listing}
            assert {good.id, evil.id} <= ids
            assert any(a["name"] == "brief.json" for a in listing)

            ok = await client.get(f"/api/tasks/{task_id}/artifacts/{good.id}/content")
            assert ok.status_code == 200
            assert ok.text == "# hello"

            blocked = await client.get(f"/api/tasks/{task_id}/artifacts/{evil.id}/content")
            assert blocked.status_code == 403

            wrong_task = await client.get(f"/api/tasks/{task_id}/artifacts/{other.id}/content")
            assert wrong_task.status_code == 404

            assert (await client.get("/api/tasks/nope/artifacts")).status_code == 404

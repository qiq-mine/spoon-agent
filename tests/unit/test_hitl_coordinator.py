"""Unit tests for HitlCoordinator: durable decisions, ownership, task status."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from spoon_agent.models.domain import Task, TaskStatus
from spoon_agent.orchestrator.hitl import HitlCoordinator
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


async def _wait_until_pending(state: SqliteStateStore, task_id: str, count: int) -> None:
    for _ in range(200):
        if await state.count_pending_hitl(task_id) == count:
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"expected {count} pending HITL requests for {task_id}")


async def test_decision_from_another_instance_reaches_the_waiting_worker(deps) -> None:
    """Nothing in this process resolves the future, so the store must carry it."""
    state, bus = deps
    task = Task(goal="g")
    await state.save_task(task)
    coordinator = HitlCoordinator(state, bus, poll_interval=0.05)

    waiting = asyncio.create_task(
        coordinator.request_decision(task.id, "s1", {"request_id": "r1", "tool": "shell"})
    )
    await _wait_until_pending(state, task.id, 1)
    assert (await state.get_task(task.id)).status == TaskStatus.WAITING_HITL

    # A different API instance only has the store; it never sees the future.
    await state.resolve_hitl_request("r1", "approve", {"action": "approve", "note": "ok"})

    assert await asyncio.wait_for(waiting, 5) == {"action": "approve", "note": "ok"}
    assert (await state.get_task(task.id)).status == TaskStatus.RUNNING


async def test_same_instance_resolve_does_not_wait_for_the_poll_interval(deps) -> None:
    state, bus = deps
    task = Task(goal="g")
    await state.save_task(task)
    coordinator = HitlCoordinator(state, bus, poll_interval=3600)

    waiting = asyncio.create_task(
        coordinator.request_decision(task.id, "s1", {"request_id": "r1", "tool": "shell"})
    )
    await _wait_until_pending(state, task.id, 1)

    assert await coordinator.resolve(task.id, "r1", {"action": "approve"}) is True
    assert await asyncio.wait_for(waiting, 5) == {"action": "approve"}


async def test_resolve_requires_the_request_to_belong_to_the_task(deps) -> None:
    state, bus = deps
    owner, other = Task(goal="owner"), Task(goal="other")
    await state.save_task(owner)
    await state.save_task(other)
    await state.save_hitl_request("r1", owner.id, "s1", {"tool": "shell"})
    coordinator = HitlCoordinator(state, bus)

    assert await coordinator.resolve(other.id, "r1", {"action": "approve"}) is False
    row = await state.get_hitl_request("r1")
    assert row is not None and row["status"] == "pending"

    assert await coordinator.resolve(owner.id, "r1", {"action": "approve"}) is True


async def test_resolve_persists_the_decision_and_settles_the_request(deps) -> None:
    state, bus = deps
    task = Task(goal="g")
    await state.save_task(task)
    await state.save_hitl_request("r1", task.id, None, {"tool": "shell", "args": {"cmd": "rm"}})
    coordinator = HitlCoordinator(state, bus)

    assert await coordinator.resolve(task.id, "r1", {"action": "edit", "edited_args": {}}) is True

    row = await state.get_hitl_request("r1")
    assert row["status"] == "edit"
    assert row["data"]["decision"] == {"action": "edit", "edited_args": {}}
    assert row["data"]["tool"] == "shell"
    # Settled requests are never resolvable again.
    assert await coordinator.resolve(task.id, "r1", {"action": "approve"}) is False
    assert await coordinator.resolve(task.id, "nope", {"action": "approve"}) is False


async def test_task_stays_waiting_hitl_while_another_request_is_pending(deps) -> None:
    state, bus = deps
    task = Task(goal="g")
    await state.save_task(task)
    coordinator = HitlCoordinator(state, bus, poll_interval=0.05)

    first = asyncio.create_task(
        coordinator.request_decision(task.id, "s1", {"request_id": "r1", "tool": "a"})
    )
    second = asyncio.create_task(
        coordinator.request_decision(task.id, "s2", {"request_id": "r2", "tool": "b"})
    )
    await _wait_until_pending(state, task.id, 2)

    assert await coordinator.resolve(task.id, "r1", {"action": "approve"}) is True
    await asyncio.wait_for(first, 5)
    assert (await state.get_task(task.id)).status == TaskStatus.WAITING_HITL

    assert await coordinator.resolve(task.id, "r2", {"action": "approve"}) is True
    await asyncio.wait_for(second, 5)
    assert (await state.get_task(task.id)).status == TaskStatus.RUNNING

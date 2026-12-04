"""Unit tests: SQLite connections must not strand write transactions (issue #23).

The state store and the event bus open separate connections to the same file,
so a transaction left open by a cancelled publish used to hold the WAL write
lock until busy_timeout expired — the gateway hit this on shutdown, when it
cancels runners and then writes their terminal status.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path

import pytest

from spoon_agent.models.domain import Event, PlanGraph, Step, Task
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore


@pytest.fixture
async def backends(tmp_path: Path):
    db_path = tmp_path / "db.sqlite"
    state = SqliteStateStore(db_path=db_path, workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=db_path)
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


async def test_publish_leaves_no_open_transaction(backends) -> None:
    _, bus = backends
    await bus.publish(Event(task_id="t1", event_type="worker.token", payload={"text": "x"}))
    assert bus.db.in_transaction is False


async def test_a_cancelled_publish_does_not_block_the_other_connection(backends) -> None:
    state, bus = backends

    async def publish_many() -> None:
        for i in range(500):
            await bus.publish(
                Event(task_id="t1", event_type="worker.token", payload={"text": str(i)})
            )

    publishing = asyncio.create_task(publish_many())
    await asyncio.sleep(0.02)
    publishing.cancel()
    with suppress(asyncio.CancelledError):
        await publishing

    assert bus.db.in_transaction is False
    # The old implicit transaction made this wait out the 5s busy_timeout.
    task = Task(goal="g")
    await asyncio.wait_for(state.save_task(task), timeout=2)
    stored = await state.get_task(task.id)
    assert stored is not None and stored.goal == "g"


async def test_save_plan_rolls_back_when_a_step_write_fails(
    backends, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Autocommit removed the implicit grouping, so save_plan opens its own."""
    state, _ = backends
    await state.save_plan(PlanGraph(task_id="t1", steps=[Step(id="s1", title="a", goal="a")]))

    real_execute = state.db.execute

    async def fail_on_steps(sql: str, params=None):
        if "INSERT INTO steps" in sql:
            raise RuntimeError("boom")
        return await real_execute(sql, params)

    monkeypatch.setattr(state.db, "execute", fail_on_steps)
    with pytest.raises(RuntimeError, match="boom"):
        await state.save_plan(
            PlanGraph(task_id="t1", version=2, steps=[Step(id="s2", title="b", goal="b")])
        )
    monkeypatch.setattr(state.db, "execute", real_execute)

    fetched = await state.get_plan("t1")
    assert fetched is not None
    assert fetched.version == 1
    assert [s.id for s in fetched.steps] == ["s1"]
    assert state.db.in_transaction is False

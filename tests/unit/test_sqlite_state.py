"""Unit tests for the SQLite state store and event bus."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from spoon_agent.models.domain import Artifact, Event, PlanGraph, Step, StepStatus, Task, TaskStatus
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore


@pytest.fixture
async def store(tmp_path: Path):
    s = SqliteStateStore(db_path=tmp_path / "state.db", workspace_root=tmp_path / "workspaces")
    await s.init()
    yield s
    await s.aclose()


@pytest.fixture
async def bus(tmp_path: Path):
    b = SqliteEventBus(db_path=tmp_path / "state.db")
    await b.init()
    yield b
    await b.aclose()


async def test_save_task_initializes_workspace(store: SqliteStateStore, tmp_path: Path) -> None:
    task = Task(goal="demo", scenario="general")
    await store.save_task(task)

    assert task.workspace_dir == str(tmp_path / "workspaces" / task.id)
    assert Path(task.workspace_dir).is_dir()

    loaded = await store.get_task(task.id)
    assert loaded is not None
    assert loaded.goal == "demo"
    assert loaded.workspace_dir == task.workspace_dir


async def test_task_status_roundtrip_and_listing(store: SqliteStateStore) -> None:
    t1 = Task(goal="a")
    t2 = Task(goal="b")
    await store.save_task(t1)
    await store.save_task(t2)

    t1.status = TaskStatus.RUNNING
    await store.save_task(t1)

    loaded = await store.get_task(t1.id)
    assert loaded is not None and loaded.status == TaskStatus.RUNNING

    tasks = await store.list_tasks()
    assert {t.id for t in tasks} == {t1.id, t2.id}


async def test_plan_and_steps_roundtrip(store: SqliteStateStore) -> None:
    plan = PlanGraph(
        task_id="task_x",
        steps=[
            Step(id="s1", title="one", goal="g1"),
            Step(id="s2", title="two", goal="g2", depends_on=["s1"]),
        ],
    )
    await store.save_plan(plan)

    loaded = await store.get_plan("task_x")
    assert loaded is not None
    assert [s.id for s in loaded.steps] == ["s1", "s2"]

    loaded.steps[0].status = StepStatus.COMPLETED
    loaded.version = 2
    await store.save_plan(loaded)

    reloaded = await store.get_plan("task_x")
    assert reloaded is not None
    assert reloaded.version == 2
    assert reloaded.steps[0].status == StepStatus.COMPLETED

    cursor = await store.db.execute("SELECT step_id, status FROM steps ORDER BY step_id")
    rows = {r["step_id"]: r["status"] for r in await cursor.fetchall()}
    assert rows == {"s1": "completed", "s2": "pending"}


async def test_replanned_steps_are_deleted_from_the_steps_table(
    store: SqliteStateStore,
) -> None:
    """A replan keeps completed steps and adds replacements; the dropped step's
    row must not survive, or the table describes a plan that no longer exists."""
    await store.save_plan(
        PlanGraph(
            task_id="task_y",
            steps=[
                Step(id="s1", title="one", goal="g1", status=StepStatus.COMPLETED),
                Step(id="bad", title="two", goal="g2", status=StepStatus.FAILED),
            ],
        )
    )
    await store.save_plan(PlanGraph(task_id="task_z", steps=[Step(id="keep", title="k", goal="g")]))

    await store.save_plan(
        PlanGraph(
            task_id="task_y",
            version=2,
            replans_used=1,
            steps=[
                Step(id="s1", title="one", goal="g1", status=StepStatus.COMPLETED),
                Step(id="fix", title="recovery", goal="g3"),
            ],
        )
    )

    cursor = await store.db.execute("SELECT task_id, step_id FROM steps ORDER BY task_id")
    assert {(r["task_id"], r["step_id"]) for r in await cursor.fetchall()} == {
        ("task_y", "s1"),
        ("task_y", "fix"),
        ("task_z", "keep"),
    }


async def test_saving_an_empty_plan_clears_its_steps(store: SqliteStateStore) -> None:
    await store.save_plan(
        PlanGraph(task_id="task_e", steps=[Step(id="s1", title="t", goal="g")])
    )
    await store.save_plan(PlanGraph(task_id="task_e", version=2, steps=[]))

    cursor = await store.db.execute("SELECT step_id FROM steps WHERE task_id = 'task_e'")
    assert await cursor.fetchall() == []


async def test_artifacts_roundtrip(store: SqliteStateStore) -> None:
    a1 = Artifact(task_id="task_a", step_id="s1", name="report.md", path="/tmp/report.md")
    a2 = Artifact(task_id="task_a", name="data.json", path="/tmp/data.json")
    await store.save_artifact(a1)
    await store.save_artifact(a2)

    listed = await store.list_artifacts("task_a")
    assert {a.id for a in listed} == {a1.id, a2.id}

    fetched = await store.get_artifact(a1.id)
    assert fetched is not None and fetched.name == "report.md"
    assert await store.get_artifact("missing") is None


async def test_cancel_flags(store: SqliteStateStore) -> None:
    assert not await store.is_cancelled("task_c")
    await store.request_cancel("task_c")
    assert await store.is_cancelled("task_c")
    await store.clear_cancel("task_c")
    assert not await store.is_cancelled("task_c")


async def test_hitl_request_lifecycle(store: SqliteStateStore) -> None:
    await store.save_hitl_request("h1", "task_h", "s1", {"tool": "shell", "args": ["rm"]})
    req = await store.get_hitl_request("h1")
    assert req is not None
    assert req["status"] == "pending"
    assert req["data"] == {"tool": "shell", "args": ["rm"]}

    await store.resolve_hitl_request("h1", "approved")
    req = await store.get_hitl_request("h1")
    assert req is not None and req["status"] == "approved"


async def test_publish_assigns_monotonic_seq(bus: SqliteEventBus) -> None:
    e1 = await bus.publish(Event(task_id="t1", event_type="task.started"))
    e2 = await bus.publish(Event(task_id="t1", event_type="step.started"))
    e3 = await bus.publish(Event(task_id="t2", event_type="task.started"))

    assert e1.seq > 0
    assert e2.seq == e1.seq + 1
    assert e3.seq == e2.seq + 1


async def test_subscribe_replays_history_then_follows_live(bus: SqliteEventBus) -> None:
    for i in range(3):
        await bus.publish(Event(task_id="t1", event_type=f"e{i}"))

    stream = bus.subscribe("t1", after_seq=0)
    iterator = stream.__aiter__()

    replayed = [await asyncio.wait_for(iterator.__anext__(), 1) for _ in range(3)]
    assert [e.event_type for e in replayed] == ["e0", "e1", "e2"]

    live = await bus.publish(Event(task_id="t1", event_type="live"))
    received = await asyncio.wait_for(iterator.__anext__(), 1)
    assert received.event_type == "live"
    assert received.seq == live.seq


async def test_subscribe_respects_after_seq(bus: SqliteEventBus) -> None:
    e1 = await bus.publish(Event(task_id="t1", event_type="old"))
    await bus.publish(Event(task_id="t1", event_type="new"))

    stream = bus.subscribe("t1", after_seq=e1.seq)
    first = await asyncio.wait_for(stream.__anext__(), 1)
    assert first.event_type == "new"


async def test_live_events_published_during_replay_are_not_lost(bus: SqliteEventBus) -> None:
    await bus.publish(Event(task_id="t1", event_type="history"))

    stream = bus.subscribe("t1", after_seq=0)
    iterator = stream.__aiter__()
    first = await asyncio.wait_for(iterator.__anext__(), 1)
    assert first.event_type == "history"

    # Publishing while the subscriber is attached must reach it exactly once.
    await bus.publish(Event(task_id="t1", event_type="concurrent"))
    seen = [await asyncio.wait_for(iterator.__anext__(), 1)]
    assert [e.event_type for e in seen] == ["concurrent"]

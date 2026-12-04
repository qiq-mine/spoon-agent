"""Unit tests for LLMPlanner and DAGScheduler."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from pathlib import Path

import pytest

from spoon_agent.models.domain import (
    Event,
    PlanGraph,
    Step,
    StepStatus,
    Task,
    TaskStatus,
)
from spoon_agent.orchestrator.dag_scheduler import DAGScheduler
from spoon_agent.orchestrator.planner import LLMPlanner, PlanningError
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore
from spoon_agent.worker.runner import HITL_RESOLVED_EVENT, HITL_WAITING_EVENT


class ScriptedWorker:
    """Worker stub with per-step attempt counts, delays and failure scripts."""

    def __init__(self) -> None:
        self.attempts: dict[str, int] = defaultdict(int)
        self.contexts: dict[str, str] = {}
        self.fail_times: dict[str, int] = {}
        self.delays: dict[str, float] = {}
        self.order: list[str] = []

    async def run_step(self, task, step, profile, context: str = ""):
        self.attempts[step.id] += 1
        self.contexts[step.id] = context
        self.order.append(step.id)
        if self.delays.get(step.id):
            await asyncio.sleep(self.delays[step.id])
        if self.attempts[step.id] <= self.fail_times.get(step.id, 0):
            yield Event(
                task_id=task.id, step_id=step.id, event_type="worker.error",
                payload={"message": f"boom-{step.id}"},
            )
            return
        yield Event(
            task_id=task.id, step_id=step.id, event_type="step.result",
            payload={"summary": f"done-{step.id}"},
        )


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


# -- LLMPlanner ---------------------------------------------------------------


async def test_planner_parses_valid_json() -> None:
    async def llm(prompt: str) -> str:
        return json.dumps(
            {
                "steps": [
                    {"id": "s1", "title": "research", "goal": "g1", "worker_role": "researcher"},
                    {"id": "s2", "title": "write", "goal": "g2", "worker_role": "writer",
                     "depends_on": ["s1"]},
                ]
            }
        )

    plan = await LLMPlanner(llm).plan(Task(id="t1", goal="report"))
    assert [s.id for s in plan.steps] == ["s1", "s2"]
    assert plan.steps[1].depends_on == ["s1"]


async def test_planner_handles_markdown_fences() -> None:
    async def llm(prompt: str) -> str:
        body = json.dumps({"steps": [{"id": "s1", "title": "t", "goal": "g"}]})
        return f"```json\n{body}\n```"

    plan = await LLMPlanner(llm).plan(Task(id="t1", goal="x"))
    assert len(plan.steps) == 1


async def test_planner_rejects_invalid_output() -> None:
    async def bad_json(prompt: str) -> str:
        return "not json at all"

    with pytest.raises(PlanningError):
        await LLMPlanner(bad_json).plan(Task(id="t1", goal="x"))

    async def cyclic(prompt: str) -> str:
        return json.dumps({"steps": [
            {"id": "a", "title": "a", "goal": "a", "depends_on": ["b"]},
            {"id": "b", "title": "b", "goal": "b", "depends_on": ["a"]},
        ]})

    with pytest.raises(PlanningError, match="cycle"):
        await LLMPlanner(cyclic).plan(Task(id="t1", goal="x"))

    async def dangling(prompt: str) -> str:
        return json.dumps({"steps": [
            {"id": "a", "title": "a", "goal": "a", "depends_on": ["ghost"]},
        ]})

    with pytest.raises(PlanningError, match="unknown step"):
        await LLMPlanner(dangling).plan(Task(id="t1", goal="x"))


async def test_replan_keeps_completed_steps() -> None:
    responses = iter(
        [
            json.dumps({"steps": [{"id": "fix1", "title": "fix", "goal": "repair",
                                   "depends_on": ["s1"]}]}),
        ]
    )

    async def llm(prompt: str) -> str:
        return next(responses)

    current = PlanGraph(
        task_id="t1",
        steps=[
            Step(id="s1", title="done", goal="g", status=StepStatus.COMPLETED,
                 result_summary="ok"),
            Step(id="s2", title="failed", goal="g", status=StepStatus.FAILED, error="boom"),
        ],
    )
    planner = LLMPlanner(llm)
    merged = await planner.replan(Task(id="t1", goal="x"), current, current.steps[1])

    assert merged.version == 2
    ids = [s.id for s in merged.steps]
    assert "s1" in ids and "s2" not in ids and "fix1" in ids
    assert not merged.has_cycles()

    assert merged.replans_used == 1

    exhausted = merged.model_copy(update={"replans_used": planner.max_replans})
    with pytest.raises(PlanningError, match="budget"):
        await planner.replan(Task(id="t1", goal="x"), exhausted, exhausted.steps[0])


async def test_replan_budget_is_per_task_not_per_planner() -> None:
    """The gateway shares one planner across tasks; each task gets its own budget."""
    async def llm(prompt: str) -> str:
        return json.dumps({"steps": [{"id": "fix", "title": "fix", "goal": "g"}]})

    planner = LLMPlanner(llm, max_replans=1)
    for task_id in ("t1", "t2", "t3"):
        current = PlanGraph(
            task_id=task_id,
            steps=[Step(id="bad", title="t", goal="g", status=StepStatus.FAILED, error="boom")],
        )
        merged = await planner.replan(Task(id=task_id, goal="x"), current, current.steps[0])
        assert merged.replans_used == 1
        assert [s.id for s in merged.steps] == ["fix"]


async def test_a_rejected_replan_does_not_consume_the_budget() -> None:
    responses = iter([
        "not json at all",
        json.dumps({"steps": [{"id": "ok", "title": "t", "goal": "g"}]}),
    ])

    async def llm(prompt: str) -> str:
        return next(responses)

    planner = LLMPlanner(llm, max_replans=1)
    current = PlanGraph(
        task_id="t1",
        steps=[Step(id="bad", title="t", goal="g", status=StepStatus.FAILED, error="boom")],
    )

    with pytest.raises(PlanningError, match="no JSON object"):
        await planner.replan(Task(id="t1", goal="x"), current, current.steps[0])
    assert current.replans_used == 0

    merged = await planner.replan(Task(id="t1", goal="x"), current, current.steps[0])
    assert merged.replans_used == 1


async def test_replan_rejects_duplicate_ids_among_new_steps() -> None:
    """PlanGraph.by_id folds duplicates, so a repeated id would silently drop a step."""
    async def llm(prompt: str) -> str:
        return json.dumps({"steps": [
            {"id": "same", "title": "a", "goal": "g"},
            {"id": "same", "title": "b", "goal": "g"},
        ]})

    planner = LLMPlanner(llm)
    current = PlanGraph(
        task_id="t1",
        steps=[
            Step(id="s1", title="done", goal="g", status=StepStatus.COMPLETED),
            Step(id="bad", title="t", goal="g", status=StepStatus.FAILED, error="boom"),
        ],
    )
    with pytest.raises(PlanningError, match="duplicate step ids"):
        await planner.replan(Task(id="t1", goal="x"), current, current.steps[1])


# -- DAGScheduler ----------------------------------------------------------------


def _diamond_plan(task_id: str) -> PlanGraph:
    return PlanGraph(
        task_id=task_id,
        steps=[
            Step(id="s1", title="root", goal="g"),
            Step(id="s2", title="left", goal="g", depends_on=["s1"]),
            Step(id="s3", title="right", goal="g", depends_on=["s1"]),
            Step(id="s4", title="join", goal="g", depends_on=["s2", "s3"]),
        ],
    )


async def test_scheduler_runs_diamond_dag(deps) -> None:
    state, bus = deps
    worker = ScriptedWorker()
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="diamond")
    await state.save_task(task)

    status = await scheduler.run(task, _diamond_plan(task.id))

    assert status == TaskStatus.COMPLETED
    assert worker.order[0] == "s1"
    assert worker.order[-1] == "s4"
    assert set(worker.order[1:3]) == {"s2", "s3"}

    plan = await state.get_plan(task.id)
    assert plan is not None
    assert all(s.status == StepStatus.COMPLETED for s in plan.steps)
    assert plan.steps[1].result_summary == "done-s2"

    # downstream context includes upstream summaries
    assert "done-s1" in worker.contexts["s2"]
    assert "done-s2" in worker.contexts["s4"] and "done-s3" in worker.contexts["s4"]


async def test_scheduler_retries_failing_step(deps) -> None:
    state, bus = deps
    worker = ScriptedWorker()
    worker.fail_times["s1"] = 1
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="retry me")
    await state.save_task(task)

    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g", max_retries=2)])
    status = await scheduler.run(task, plan)

    assert status == TaskStatus.COMPLETED
    assert worker.attempts["s1"] == 2
    assert plan.steps[0].retry_count == 1


async def test_scheduler_fails_after_retries_exhausted(deps) -> None:
    state, bus = deps
    worker = ScriptedWorker()
    worker.fail_times["s1"] = 99
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="doomed")
    await state.save_task(task)

    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g", max_retries=1)])
    status = await scheduler.run(task, plan)

    assert status == TaskStatus.FAILED
    assert worker.attempts["s1"] == 2
    assert task.status == TaskStatus.FAILED


async def test_scheduler_timeout_marks_step_failed(deps) -> None:
    state, bus = deps
    worker = ScriptedWorker()
    worker.delays["s1"] = 0.2
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="slow")
    await state.save_task(task)

    plan = PlanGraph(
        task_id=task.id,
        steps=[Step(id="s1", title="t", goal="g", timeout_seconds=0, max_retries=0)],
    )
    status = await scheduler.run(task, plan)
    assert status == TaskStatus.FAILED
    assert "timed out" in (plan.steps[0].error or "")


async def test_scheduler_replans_on_failure(deps) -> None:
    state, bus = deps
    worker = ScriptedWorker()
    worker.fail_times["bad"] = 99

    async def llm(prompt: str) -> str:
        assert "failed" in prompt.lower() or "Failed" in prompt
        return json.dumps({"steps": [{"id": "good", "title": "recover", "goal": "g"}]})

    scheduler = DAGScheduler(state, bus, worker, planner=LLMPlanner(llm))
    task = Task(goal="recoverable")
    await state.save_task(task)

    plan = PlanGraph(
        task_id=task.id, steps=[Step(id="bad", title="t", goal="g", max_retries=0)]
    )
    status = await scheduler.run(task, plan)

    assert status == TaskStatus.COMPLETED
    final = await state.get_plan(task.id)
    assert final is not None
    ids = {s.id for s in final.steps}
    assert "good" in ids and "bad" not in ids


async def test_scheduler_and_planner_share_one_replan_budget(deps) -> None:
    state, bus = deps

    async def never(prompt: str) -> str:
        raise AssertionError("the LLM must not be called once the budget is gone")

    def failing_plan(task_id: str, replans_used: int = 0) -> PlanGraph:
        return PlanGraph(
            task_id=task_id,
            replans_used=replans_used,
            steps=[Step(id="bad", title="t", goal="g", max_retries=0)],
        )

    # The scheduler's ceiling stops it from asking for a replan at all.
    worker = ScriptedWorker()
    worker.fail_times["bad"] = 99
    scheduler = DAGScheduler(
        state, bus, worker, planner=LLMPlanner(never, max_replans=2), max_replans=0
    )
    task = Task(goal="g")
    await state.save_task(task)
    plan = failing_plan(task.id)
    assert await scheduler.run(task, plan) == TaskStatus.FAILED
    assert plan.replans_used == 0
    assert task.status == TaskStatus.FAILED

    # A budget the plan has already spent is refused by the planner, and the
    # refusal must not be counted as another replan.
    worker2 = ScriptedWorker()
    worker2.fail_times["bad"] = 99
    scheduler2 = DAGScheduler(
        state, bus, worker2, planner=LLMPlanner(never, max_replans=1), max_replans=2
    )
    task2 = Task(goal="g2")
    await state.save_task(task2)
    assert await scheduler2.run(task2, failing_plan(task2.id, replans_used=1)) == TaskStatus.FAILED

    stored = await state.get_plan(task2.id)
    assert stored is not None and stored.replans_used == 1


async def test_scheduler_honors_cancel(deps) -> None:
    state, bus = deps
    worker = ScriptedWorker()
    worker.delays["s1"] = 0.1
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="cancellable")
    await state.save_task(task)
    await state.request_cancel(task.id)

    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])
    status = await scheduler.run(task, plan)

    assert status == TaskStatus.CANCELLED
    assert plan.steps[0].status == StepStatus.SKIPPED


async def _bus_event_types(bus: SqliteEventBus, task_id: str) -> list[str]:
    cursor = await bus.db.execute(
        "SELECT event_type FROM events WHERE task_id = ? ORDER BY seq", (task_id,)
    )
    return [row["event_type"] for row in await cursor.fetchall()]


class HitlWaitingWorker:
    """Suspends longer than the step timeout between the two HITL markers."""

    def __init__(self, wait: float) -> None:
        self.wait = wait
        self.closed = False

    async def run_step(self, task, step, profile, context: str = ""):
        try:
            yield Event(task_id=task.id, step_id=step.id, event_type=HITL_WAITING_EVENT,
                        payload={})
            await asyncio.sleep(self.wait)
            yield Event(task_id=task.id, step_id=step.id, event_type=HITL_RESOLVED_EVENT,
                        payload={})
            yield Event(task_id=task.id, step_id=step.id, event_type="step.result",
                        payload={"summary": "ok"})
        finally:
            self.closed = True


class HangingWorker:
    """Never yields again, so the step timeout has to cut it off."""

    def __init__(self) -> None:
        self.closed = False

    async def run_step(self, task, step, profile, context: str = ""):
        try:
            yield Event(task_id=task.id, step_id=step.id, event_type="worker.token",
                        payload={"text": "starting"})
            await asyncio.sleep(30)
        finally:
            self.closed = True


class CancelAwareWorker:
    """Reports cancellation the way HarnessWorkerAdapter does."""

    def __init__(self, state) -> None:
        self._state = state
        self.attempts = 0

    async def run_step(self, task, step, profile, context: str = ""):
        self.attempts += 1
        for _ in range(500):
            await asyncio.sleep(0.02)
            if await self._state.is_cancelled(task.id):
                yield Event(task_id=task.id, step_id=step.id, event_type="worker.error",
                            payload={"message": "cancelled by user"})
                return
        yield Event(task_id=task.id, step_id=step.id, event_type="step.result",
                    payload={"summary": "too late"})


async def test_hitl_wait_does_not_count_against_the_step_timeout(deps) -> None:
    state, bus = deps
    worker = HitlWaitingWorker(wait=1.5)
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="g")
    await state.save_task(task)
    plan = PlanGraph(task_id=task.id,
                     steps=[Step(id="s1", title="t", goal="g", timeout_seconds=1)])

    assert await scheduler.run(task, plan) == TaskStatus.COMPLETED
    assert plan.steps[0].status == StepStatus.COMPLETED
    assert "step.timeout" not in await _bus_event_types(bus, task.id)
    assert worker.closed is True


async def test_step_timeout_closes_the_worker_stream(deps) -> None:
    state, bus = deps
    worker = HangingWorker()
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="g")
    await state.save_task(task)
    plan = PlanGraph(
        task_id=task.id,
        steps=[Step(id="s1", title="t", goal="g", timeout_seconds=1, max_retries=0)],
    )

    assert await scheduler.run(task, plan) == TaskStatus.FAILED
    assert str(plan.steps[0].error).startswith("step timed out")
    assert "step.timeout" in await _bus_event_types(bus, task.id)
    # Closing the stream is what tells the worker to stop the sandboxed agent.
    assert worker.closed is True


async def test_cancel_during_a_wave_skips_the_step_without_retrying(deps) -> None:
    state, bus = deps
    worker = CancelAwareWorker(state)
    scheduler = DAGScheduler(state, bus, worker)
    task = Task(goal="g")
    await state.save_task(task)
    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])

    running = asyncio.create_task(scheduler.run(task, plan))
    await asyncio.sleep(0.05)
    await state.request_cancel(task.id)

    assert await running == TaskStatus.CANCELLED
    assert plan.steps[0].status == StepStatus.SKIPPED
    assert worker.attempts == 1
    types = await _bus_event_types(bus, task.id)
    assert "step.cancelled" in types
    assert "step.retrying" not in types
    assert "step.completed" not in types


class StubVerifier:
    def __init__(self, task_ok: bool) -> None:
        self.task_ok = task_ok
        self.task_calls = 0

    async def verify_step(self, task, step, artifacts) -> bool:
        return True

    async def verify_task(self, task, plan, artifacts) -> bool:
        self.task_calls += 1
        return self.task_ok


class ArtifactWorker:
    async def run_step(self, task, step, profile, context: str = ""):
        yield Event(
            task_id=task.id, step_id=step.id, event_type="step.result",
            payload={
                "summary": "wrote report",
                "artifacts": [{
                    "name": "report.md",
                    "path": f"{task.workspace_dir}/report.md",
                    "mime_type": "text/markdown",
                }],
            },
        )


async def test_scheduler_task_level_verification(deps) -> None:
    state, bus = deps
    for ok, expected in ((True, TaskStatus.COMPLETED), (False, TaskStatus.FAILED)):
        verifier = StubVerifier(task_ok=ok)
        scheduler = DAGScheduler(state, bus, ScriptedWorker(), verifier=verifier)
        task = Task(goal=f"verify-{ok}")
        await state.save_task(task)
        plan = PlanGraph(task_id=task.id, steps=[Step(id=f"s-{ok}", title="t", goal="g")])
        status = await scheduler.run(task, plan)
        assert status == expected
        assert verifier.task_calls == 1


async def test_scheduler_captures_artifacts(deps) -> None:
    state, bus = deps
    scheduler = DAGScheduler(state, bus, ArtifactWorker())
    task = Task(goal="produce artifacts")
    await state.save_task(task)
    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])

    status = await scheduler.run(task, plan)
    assert status == TaskStatus.COMPLETED

    artifacts = await state.list_artifacts(task.id)
    reports = [item for item in artifacts if item.name == "report.md"]
    assert len(reports) == 1
    assert reports[0].step_id == "s1"
    assert reports[0].path.endswith("/report.md")

    replayed = []
    stream = bus.subscribe(task.id).__aiter__()
    while True:
        try:
            replayed.append(await asyncio.wait_for(stream.__anext__(), 0.2))
        except TimeoutError:
            break
    assert any(e.event_type == "artifact.created" for e in replayed)

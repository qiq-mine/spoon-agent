"""A task's docker sandbox must be handed back to the host when the task ends.

`docker_backend_spec` pins one named container per workspace so worker steps and
acceptance commands share it, and nano-harness' `close()` only detaches. Without
reclamation every task leaks a running container, so these tests pin the three
rules from the issue: terminal states destroy, a task waiting on a human does
not, and a failing destroy never changes the task's outcome.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from spoon_agent.models.domain import Event, PlanGraph, Step, Task, TaskStatus
from spoon_agent.orchestrator.dag_scheduler import DAGScheduler
from spoon_agent.orchestrator.linear import LinearTaskRunner
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore
from spoon_agent.worker.sandbox import SandboxReclaimer

LOGGER_NAME = "spoon_agent.worker.sandbox"


class FakeBackend:
    def __init__(self, workspace: str) -> None:
        self.workspace = workspace
        self.destroyed = False

    def destroy(self) -> None:
        self.destroyed = True


class ExplodingBackend(FakeBackend):
    def destroy(self) -> None:
        raise RuntimeError("container is already gone")


class RecordingFactory:
    """Stands in for resolve_docker_backend and records what it handed out."""

    def __init__(self, *, backend: type[FakeBackend] = FakeBackend, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.backends: list[FakeBackend] = []
        self._backend = backend
        self._fail = fail

    def __call__(self, workspace_dir: str) -> FakeBackend:
        self.calls.append(workspace_dir)
        if self._fail:
            raise RuntimeError("docker daemon unreachable")
        made = self._backend(workspace_dir)
        self.backends.append(made)
        return made


class ScriptedWorker:
    """Completes every step, optionally asserting nothing was reclaimed yet."""

    def __init__(self, factory: RecordingFactory | None = None) -> None:
        self._factory = factory
        self.seen_calls: list[list[str]] = []

    async def run_step(self, task, step, profile, context: str = ""):
        if self._factory is not None:
            self.seen_calls.append(list(self._factory.calls))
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


# -- SandboxReclaimer --------------------------------------------------------


async def test_destroy_removes_the_container_of_the_workspace(tmp_path: Path) -> None:
    factory = RecordingFactory()
    reclaimer = SandboxReclaimer(backend_factory=factory)

    assert await reclaimer.destroy(str(tmp_path)) is True
    assert factory.calls == [str(tmp_path)]
    assert [b.destroyed for b in factory.backends] == [True]


async def test_destroy_without_a_workspace_never_touches_docker() -> None:
    factory = RecordingFactory()
    reclaimer = SandboxReclaimer(backend_factory=factory)

    assert await reclaimer.destroy(None) is False
    assert await reclaimer.destroy("") is False
    assert factory.calls == []


async def test_a_failing_destroy_is_logged_instead_of_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER_NAME)
    unresolvable = SandboxReclaimer(backend_factory=RecordingFactory(fail=True))
    exploding = SandboxReclaimer(backend_factory=RecordingFactory(backend=ExplodingBackend))

    assert await unresolvable.destroy(str(tmp_path)) is False
    assert await exploding.destroy(str(tmp_path)) is False
    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.WARNING]


async def test_a_task_awaiting_a_human_keeps_its_sandbox(deps) -> None:
    state, _ = deps
    factory = RecordingFactory()
    reclaimer = SandboxReclaimer(backend_factory=factory)
    task = Task(goal="needs a human")
    await state.save_task(task)
    await state.save_hitl_request("h1", task.id, "s1", {"tool": "shell"})

    assert await reclaimer.destroy_for_task(state, task) is False
    assert factory.calls == []

    await state.resolve_hitl_request("h1", "approved")
    assert await reclaimer.destroy_for_task(state, task) is True
    assert factory.calls == [task.workspace_dir]
    assert factory.backends[0].destroyed is True


async def test_a_task_without_a_workspace_has_nothing_to_reclaim(deps) -> None:
    state, _ = deps
    factory = RecordingFactory()
    task = Task(goal="no workspace")  # never saved, so workspace_dir is empty

    assert await SandboxReclaimer(backend_factory=factory).destroy_for_task(state, task) is False
    assert factory.calls == []


# -- DAGScheduler ------------------------------------------------------------


async def _run_to(status: TaskStatus, deps, factory: RecordingFactory) -> Task:
    state, bus = deps
    worker = ScriptedWorker(factory)
    scheduler = DAGScheduler(state, bus, worker, sandbox=SandboxReclaimer(backend_factory=factory))
    task = Task(goal=f"reclaim on {status}")
    await state.save_task(task)
    if status is TaskStatus.CANCELLED:
        await state.request_cancel(task.id)
        plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])
    elif status is TaskStatus.FAILED:
        class FailingWorker:
            async def run_step(self, task, step, profile, context: str = ""):
                yield Event(
                    task_id=task.id, step_id=step.id, event_type="worker.error",
                    payload={"message": "boom"},
                )

        scheduler = DAGScheduler(
            state, bus, FailingWorker(),
            sandbox=SandboxReclaimer(backend_factory=factory),
        )
        plan = PlanGraph(
            task_id=task.id, steps=[Step(id="s1", title="t", goal="g", max_retries=0)]
        )
    else:
        plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])

    assert await scheduler.run(task, plan) is status
    return task


@pytest.mark.parametrize("status", [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED])
async def test_every_terminal_status_destroys_the_sandbox(deps, status: TaskStatus) -> None:
    factory = RecordingFactory()
    task = await _run_to(status, deps, factory)

    assert factory.calls == [task.workspace_dir]
    assert factory.backends[0].destroyed is True


async def test_the_container_survives_until_the_task_is_terminal(deps) -> None:
    """A step still running needs its sandbox: reclamation must not start early."""
    factory = RecordingFactory()
    worker = ScriptedWorker(factory)
    state, bus = deps
    scheduler = DAGScheduler(
        state, bus, worker, sandbox=SandboxReclaimer(backend_factory=factory)
    )
    task = Task(goal="two steps")
    await state.save_task(task)
    plan = PlanGraph(
        task_id=task.id,
        steps=[
            Step(id="s1", title="one", goal="g"),
            Step(id="s2", title="two", goal="g", depends_on=["s1"]),
        ],
    )

    assert await scheduler.run(task, plan) is TaskStatus.COMPLETED
    # Nothing was reclaimed while either step was executing ...
    assert worker.seen_calls == [[], []]
    # ... and exactly one container was removed afterwards.
    assert factory.calls == [task.workspace_dir]


async def test_a_failing_reclaim_does_not_change_the_task_outcome(deps) -> None:
    factory = RecordingFactory(fail=True)
    state, bus = deps
    scheduler = DAGScheduler(
        state, bus, ScriptedWorker(), sandbox=SandboxReclaimer(backend_factory=factory)
    )
    task = Task(goal="docker is down")
    await state.save_task(task)
    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])

    assert await scheduler.run(task, plan) is TaskStatus.COMPLETED
    reloaded = await state.get_task(task.id)
    assert reloaded is not None and reloaded.status is TaskStatus.COMPLETED
    assert factory.calls == [task.workspace_dir]


async def test_a_task_waiting_for_hitl_is_not_reclaimed_by_the_scheduler(deps) -> None:
    state, bus = deps
    factory = RecordingFactory()
    task = Task(goal="parked")
    await state.save_task(task)
    await state.save_hitl_request("h1", task.id, "s1", {"tool": "shell"})
    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])
    scheduler = DAGScheduler(
        state, bus, ScriptedWorker(), sandbox=SandboxReclaimer(backend_factory=factory)
    )

    assert await scheduler.run(task, plan) is TaskStatus.COMPLETED
    assert factory.calls == []


# -- LinearTaskRunner --------------------------------------------------------


async def test_the_linear_runner_reclaims_its_sandbox_too(deps) -> None:
    state, bus = deps
    factory = RecordingFactory()
    runner = LinearTaskRunner(
        state, bus, ScriptedWorker(), sandbox=SandboxReclaimer(backend_factory=factory)
    )
    task = Task(goal="linear")
    await state.save_task(task)

    await runner.run(task)

    assert task.status is TaskStatus.COMPLETED
    assert factory.calls == [task.workspace_dir]
    assert factory.backends[0].destroyed is True

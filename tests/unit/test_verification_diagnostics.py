"""A rejected verification must say which command failed, and why.

`verify_*` still returns a bool — the scheduler, both verifiers and many tests
depend on that — so the detail travels through a context-scoped failure record.
These pin the three semantics the issue asks to keep apart: a command that ran
and failed, a sandbox that could not run it, and no runner at all.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest

from spoon_agent.models.domain import Artifact, PlanGraph, Step, Task, TaskStatus
from spoon_agent.orchestrator.dag_scheduler import DAGScheduler
from spoon_agent.orchestrator.verifier import (
    MAX_DIAGNOSTIC_OUTPUT,
    NO_RUNNER_EXIT_CODE,
    SANDBOX_UNAVAILABLE_EXIT_CODE,
    CodeVerifier,
    CommandResult,
    ResearchVerifier,
    SandboxCommandRunner,
    UnavailableCommandRunner,
    VerificationFailure,
    clear_verification_failure,
    last_verification_failure,
    record_verification_failure,
)
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore

from .test_sandbox_reclaim import ScriptedWorker

LOGGER_NAME = "spoon_agent.orchestrator.verifier"


async def _events(bus: SqliteEventBus, task_id: str, event_type: str) -> list[dict]:
    """Published events of one type, read back from the bus' own storage."""
    cursor = await bus.db.execute(
        "SELECT step_id, payload FROM events WHERE task_id = ? AND event_type = ? ORDER BY seq",
        (task_id, event_type),
    )
    rows = await cursor.fetchall()
    return [{"step_id": r["step_id"], "payload": json.loads(r["payload"])} for r in rows]


class StubRunner:
    def __init__(self, result: CommandResult) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    async def run(self, command: str, cwd: str) -> CommandResult:
        self.calls.append((command, cwd))
        return self.result


def exploding_factory(workspace_dir: str):
    raise RuntimeError("docker daemon unreachable")


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


async def _fail(verifier, task: Task) -> VerificationFailure:
    clear_verification_failure()
    assert await verifier.verify_task(task, PlanGraph(task_id=task.id), []) is False
    failure = last_verification_failure()
    assert failure is not None
    return failure


# -- the three semantics -----------------------------------------------------


async def test_a_failing_command_keeps_command_exit_code_and_output() -> None:
    runner = StubRunner(CommandResult(exit_code=2, output="FAILED tests/test_x.py"))
    failure = await _fail(CodeVerifier(runner=runner), Task(goal="g"))

    assert failure.kind == "command_failed"
    assert failure.infrastructure is False
    assert failure.command == "pytest -q"
    assert failure.exit_code == 2
    assert "FAILED tests/test_x.py" in failure.output
    assert "pytest -q" in failure.reason


async def test_a_missing_runner_is_an_infrastructure_fault() -> None:
    failure = await _fail(CodeVerifier(runner=UnavailableCommandRunner()), Task(goal="g"))

    assert failure.kind == "no_runner"
    assert failure.infrastructure is True
    assert failure.exit_code == NO_RUNNER_EXIT_CODE
    assert "never executed" in failure.reason


async def test_an_unreachable_sandbox_is_an_infrastructure_fault() -> None:
    runner = SandboxCommandRunner(backend_factory=exploding_factory)
    failure = await _fail(CodeVerifier(runner=runner), Task(goal="g"))

    assert failure.kind == "sandbox_unavailable"
    assert failure.infrastructure is True
    assert failure.exit_code == SANDBOX_UNAVAILABLE_EXIT_CODE
    assert "docker daemon unreachable" in failure.output


async def test_a_missing_binary_is_not_a_code_failure() -> None:
    """python:3.12-slim has no pytest. That must not look like a failing suite."""
    runner = StubRunner(
        CommandResult(exit_code=127, output="bash: line 1: pytest: command not found\n")
    )
    failure = await _fail(CodeVerifier(runner=runner), Task(goal="g"))

    assert failure.kind == "missing_tool"
    assert failure.infrastructure is True
    assert "SPOON_SANDBOX_IMAGE" in failure.reason
    assert "docker/sandbox/Dockerfile" in failure.reason


async def test_a_program_that_exits_127_is_still_a_code_failure() -> None:
    runner = StubRunner(CommandResult(exit_code=127, output="script aborted"))
    failure = await _fail(CodeVerifier(runner=runner), Task(goal="g"))

    assert failure.kind == "command_failed"
    assert failure.infrastructure is False


async def test_huge_output_is_truncated_before_it_reaches_an_event() -> None:
    noise = "x" * (MAX_DIAGNOSTIC_OUTPUT * 25)
    failure = await _fail(
        CodeVerifier(runner=StubRunner(CommandResult(exit_code=1, output=noise))), Task(goal="g")
    )

    assert len(failure.output) < len(noise)
    assert "truncated" in failure.output
    assert failure.as_payload()["verification"]["output"] == failure.output


# -- logging -----------------------------------------------------------------


async def test_the_failure_reaches_the_server_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER_NAME)
    await _fail(
        CodeVerifier(runner=StubRunner(CommandResult(exit_code=3, output="nope"))), Task(goal="g")
    )
    await _fail(CodeVerifier(runner=UnavailableCommandRunner()), Task(goal="g"))

    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.ERROR]
    assert "pytest -q" in caplog.records[0].getMessage()
    assert "nope" in caplog.records[0].getMessage()


# -- research deliverables ---------------------------------------------------


async def test_a_rejected_report_names_the_artifact_and_the_reason(tmp_path: Path) -> None:
    task = Task(goal="research", workspace_dir=str(tmp_path))
    report = tmp_path / "report.md"
    report.write_text("no sections here https://example.com", encoding="utf-8")
    artifact = Artifact(task_id=task.id, step_id="s1", name="report.md",
                        path=str(report), mime_type="text/markdown")

    clear_verification_failure()
    plan = PlanGraph(task_id=task.id)
    assert await ResearchVerifier().verify_task(task, plan, [artifact]) is False
    failure = last_verification_failure()

    assert failure is not None and failure.kind == "deliverable"
    assert "report.md" in failure.reason
    assert "missing required sections" in failure.reason


# -- scheduler wiring --------------------------------------------------------


async def test_task_failed_carries_the_reason_and_the_kind(deps) -> None:
    state, bus = deps
    runner = StubRunner(CommandResult(exit_code=1, output="1 failed"))
    scheduler = DAGScheduler(
        state, bus, ScriptedWorker(), verifier=CodeVerifier(runner=runner)
    )
    task = Task(goal="verify me")
    await state.save_task(task)
    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])

    assert await scheduler.run(task, plan) is TaskStatus.FAILED

    events = await _events(bus, task.id, "task.failed")
    assert events, "task.failed was never published"
    payload = events[-1]["payload"]
    assert "pytest -q" in payload["error"]
    assert payload["verification"]["kind"] == "command_failed"
    assert payload["verification"]["exit_code"] == 1
    assert payload["verification"]["output"] == "1 failed"


async def test_a_verifier_step_records_why_it_was_rejected(deps) -> None:
    state, bus = deps
    runner = StubRunner(CommandResult(exit_code=1, output="assert False"))
    scheduler = DAGScheduler(
        state, bus, ScriptedWorker(), verifier=CodeVerifier(runner=runner)
    )
    task = Task(goal="step verification")
    await state.save_task(task)
    plan = PlanGraph(
        task_id=task.id,
        steps=[Step(id="v1", title="check", goal="g", worker_role="verifier", max_retries=0)],
    )

    assert await scheduler.run(task, plan) is TaskStatus.FAILED

    step_events = [e for e in await _events(bus, task.id, "step.failed") if e["step_id"] == "v1"]
    assert step_events, "the step rejection was never published"
    error = step_events[-1]["payload"]["error"]
    assert "pytest -q" in error
    # The reason is stored on the step, so it also becomes the task-level error.
    stored = await state.get_plan(task.id)
    assert stored is not None
    failed = next(s for s in stored.steps if s.id == "v1")
    assert failed.error == error


async def test_a_passing_verification_leaves_no_failure_behind(deps) -> None:
    state, bus = deps
    scheduler = DAGScheduler(
        state, bus, ScriptedWorker(),
        verifier=CodeVerifier(runner=StubRunner(CommandResult(exit_code=0, output="ok"))),
    )
    task = Task(goal="green")
    await state.save_task(task)
    plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])
    record_verification_failure(VerificationFailure(kind="deliverable", reason="stale"))

    assert await scheduler.run(task, plan) is TaskStatus.COMPLETED
    # A leftover record from an earlier task must not be readable afterwards.
    assert last_verification_failure() is None


async def test_concurrent_steps_cannot_read_each_others_failure() -> None:
    async def child(reason: str) -> str | None:
        clear_verification_failure()
        await asyncio.sleep(0)
        record_verification_failure(VerificationFailure(kind="deliverable", reason=reason))
        await asyncio.sleep(0)
        failure = last_verification_failure()
        return failure.reason if failure else None

    assert await asyncio.gather(child("step-a"), child("step-b")) == ["step-a", "step-b"]
    # Neither child could write into the parent's context.
    assert last_verification_failure() is None

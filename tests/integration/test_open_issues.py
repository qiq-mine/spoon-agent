"""Coverage for the serve entry, collaboration topologies, watchdog and briefs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from spoon_agent.config import Settings
from spoon_agent.config.profiles import WorkerProfile, docker_backend_spec
from spoon_agent.gateway.app import create_app
from spoon_agent.models.domain import Event, PlanGraph, Step, Task, TaskStatus
from spoon_agent.orchestrator.dag_scheduler import DAGScheduler
from spoon_agent.orchestrator.topologies import expand_debate, expand_iterative
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore

from .test_task_flow import FakeWorker, wait_for_status


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


class RecordingWorker:
    def __init__(self, *, critic_failures: int = 0, body: str = "ok") -> None:
        self.critic_failures = critic_failures
        self.body = body
        self.contexts: list[tuple[str, str]] = []
        self._critic_runs = 0

    async def run_step(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> AsyncIterator[Event]:
        self.contexts.append((step.id, context))
        if profile.role == "critic":
            self._critic_runs += 1
            if self._critic_runs <= self.critic_failures:
                yield Event(
                    task_id=task.id, step_id=step.id, event_type="worker.error",
                    payload={"message": "review rejected the draft"},
                )
                return
        path = Path(task.workspace_dir or ".") / f"{step.id}.md"
        path.write_text(self.body, encoding="utf-8")
        yield Event(
            task_id=task.id,
            step_id=step.id,
            event_type="worker.message",
            payload={
                "text": self.body,
                "artifacts": [{"path": str(path), "name": path.name, "summary": "short"}],
            },
        )


class SilentWorker:
    async def run_step(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> AsyncIterator[Event]:
        await asyncio.sleep(30)
        if False:  # pragma: no cover
            yield Event(task_id=task.id, step_id=step.id, event_type="worker.message", payload={})


class LoopWorker:
    async def run_step(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> AsyncIterator[Event]:
        for _ in range(3):
            yield Event(
                task_id=task.id,
                step_id=step.id,
                event_type="worker.tool_result",
                payload={"name": "execute", "args": {"cmd": "pytest -q"}, "error": "boom"},
            )
        yield Event(
            task_id=task.id, step_id=step.id, event_type="worker.message", payload={"text": "done"}
        )


async def test_stall_and_loop_stop_the_step(deps) -> None:
    state, bus = deps
    task = Task(goal="hang", workspace_dir=str(Path(state._workspace_root)))
    await state.save_task(task)
    stalled = Step(
        id="slow", title="slow", goal="g", stall_timeout_seconds=1,
        timeout_seconds=30, max_retries=0,
    )
    status = await DAGScheduler(state, bus, SilentWorker(), max_replans=0).run(
        task, PlanGraph(task_id=task.id, steps=[stalled])
    )
    assert status == TaskStatus.FAILED
    plan = await state.get_plan(task.id)
    assert plan is not None and plan.steps[0].error.startswith("stall:")

    task2 = Task(goal="loop", workspace_dir=task.workspace_dir)
    await state.save_task(task2)
    looping = Step(id="loop", title="loop", goal="g", max_retries=0, stall_timeout_seconds=30)
    status = await DAGScheduler(state, bus, LoopWorker(), max_replans=0).run(
        task2, PlanGraph(task_id=task2.id, steps=[looping])
    )
    assert status == TaskStatus.FAILED
    plan2 = await state.get_plan(task2.id)
    assert plan2 is not None and plan2.steps[0].error.startswith("loop:")


async def test_iterative_review_rewinds_until_pass_and_stops_at_the_cap(deps) -> None:
    state, bus = deps
    task = Task(goal="draft", workspace_dir=str(Path(state._workspace_root) / "iter"))
    Path(task.workspace_dir).mkdir(parents=True)
    await state.save_task(task)
    steps = expand_iterative(
        Step(id="draft", title="Draft", goal="write", worker_role="coder"), max_review_rounds=2
    )
    worker = RecordingWorker(critic_failures=1, body="fixed")
    status = await DAGScheduler(state, bus, worker, max_replans=0).run(
        task, PlanGraph(task_id=task.id, steps=steps)
    )
    assert status == TaskStatus.COMPLETED
    assert worker._critic_runs == 2
    plan = await state.get_plan(task.id)
    assert plan is not None and plan.steps[0].review_round == 1

    task2 = Task(goal="never", workspace_dir=str(Path(state._workspace_root) / "cap"))
    Path(task2.workspace_dir).mkdir(parents=True)
    await state.save_task(task2)
    capped = expand_iterative(
        Step(id="draft", title="Draft", goal="write", worker_role="coder"), max_review_rounds=1
    )
    status = await DAGScheduler(
        state, bus, RecordingWorker(critic_failures=9), max_replans=0
    ).run(task2, PlanGraph(task_id=task2.id, steps=capped))
    assert status == TaskStatus.FAILED
    failed = await state.get_plan(task2.id)
    assert failed is not None and failed.steps[0].review_round == 1


async def test_debate_passes_artifact_paths_not_the_full_text(deps) -> None:
    state, bus = deps
    workspace = Path(state._workspace_root) / "debate"
    workspace.mkdir(parents=True)
    task = Task(goal="choose", workspace_dir=str(workspace))
    await state.save_task(task)
    body = "Y" * 2000
    worker = RecordingWorker(body=body)
    steps = expand_debate("pick a store", ["pro", "con", "risk"])
    status = await DAGScheduler(state, bus, worker, max_replans=0).run(
        task, PlanGraph(task_id=task.id, steps=steps)
    )
    assert status == TaskStatus.COMPLETED
    synth = next(text for step_id, text in worker.contexts if step_id == "debate_synthesis")
    assert "debate_1.md" in synth
    assert body not in synth
    assert len(synth) < len(body)


async def test_followup_reuses_workspace_and_briefs_are_queryable(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=1))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            created = (
                await client.post(
                    "/api/tasks", json={"goal": "first", "ticket_key": "ISSUE-1"}
                )
            ).json()
            first = await wait_for_status(client, created["id"], {"completed"})
            assert first["status"] == "completed"

            briefs = (await client.get("/api/briefs", params={"status": "completed"})).json()
            assert any(row["artifact"]["task_id"] == created["id"] for row in briefs)
            assert (await client.get("/api/briefs", params={"status": "failed"})).json() == []

            child = (
                await client.post(
                    "/api/tasks/by-ticket/ISSUE-1/followup", json={"goal": "also check logs"}
                )
            ).json()
            assert child["parent_task_id"] == created["id"]
            assert child["workspace_dir"] == first["workspace_dir"]
            assert child["ticket_key"] == "ISSUE-1"
            again = await wait_for_status(client, child["id"], {"completed"})
            assert again["status"] == "completed"
            listing = (await client.get(f"/api/tasks/{child['id']}/artifacts")).json()
            names = [item["name"] for item in listing]
            assert "brief.json" in names

            duplicate = await client.post(
                "/api/triggers",
                json={"event_type": "issue.opened", "goal": "dup", "dedupe_key": "same"},
            )
            assert duplicate.json()["accepted"] is True
            dup2 = await client.post(
                "/api/triggers",
                json={"event_type": "issue.opened", "goal": "dup", "dedupe_key": "same"},
            )
            assert dup2.json()["accepted"] is False


def test_cors_is_not_a_wildcard_and_the_sandbox_image_is_configurable() -> None:
    from spoon_agent.config.profiles import DEFAULT_SANDBOX_IMAGE, configure_sandbox

    app = create_app(settings=Settings(sandbox_image="spoon-agent-sandbox:py312"))
    try:
        cors = next(m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware")
        assert "*" not in cors.kwargs["allow_origins"]
        spec = docker_backend_spec("/tmp/ws")
        assert spec["image"] == "spoon-agent-sandbox:py312"
    finally:
        configure_sandbox(image=DEFAULT_SANDBOX_IMAGE, bootstrap_tools=False)


def test_serve_rules_are_written_down() -> None:
    root = Path(__file__).resolve().parents[2]
    assert (root / "docs" / "engineering-rules.md").is_file()
    assert (root / "docker" / "sandbox" / "Dockerfile").is_file()
    source = "\n".join(path.read_text(encoding="utf-8") for path in (root / "src").rglob("*.py"))
    assert "production wires" not in source


async def test_serve_runtime_plans_and_verifies(deps, monkeypatch) -> None:
    """The same objects `spoon-agent serve` builds, exercised through the gateway."""
    import importlib

    cli_main = importlib.import_module("spoon_agent.cli.main")
    from spoon_agent.orchestrator.verifier import CommandResult, SandboxCommandRunner

    state, bus = deps
    settings = Settings(
        model_base_url="https://llm.test/v1",
        model_api_key="k",
        model_id="m1",
        verify_commands=["python -c 'print(1)'"],
        sandbox_bootstrap_tools=False,
        db_path=str(state._db_path),
        workspace_root=str(state._workspace_root),
    )
    executed: list[str] = []

    async def fake_run(self, command: str, cwd: str) -> CommandResult:
        executed.append(command)
        return CommandResult(exit_code=0, output="ok")

    monkeypatch.setattr(SandboxCommandRunner, "run", fake_run)
    runtime = cli_main.build_runtime(settings)

    async def complete(prompt: str) -> str:
        return json.dumps(
            {"steps": [{"id": "s1", "title": "do", "goal": "g", "worker_role": "coder"}]}
        )

    runtime["planner"]._complete = complete
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=1), settings=settings, **runtime)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = (await client.get("/health")).json()
            assert health["execution_mode"] == "dag"
            assert health["task_verification"] is True
            created = await client.post(
                "/api/tasks", json={"goal": "ship", "scenario": "code"}
            )
            task_id = created.json()["id"]
            final = await wait_for_status(client, task_id, {"completed", "failed"})
            assert final["status"] == "completed"
            assert executed == ["python -c 'print(1)'"]

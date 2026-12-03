"""Unit tests for HarnessWorkerAdapter using injected fake harness agents."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from spoon_agent.config.profiles import DEFAULT_PROFILES, SandboxType, WorkerProfile
from spoon_agent.models.domain import Step, Task
from spoon_agent.state.sqlite import SqliteStateStore
from spoon_agent.worker.harness_adapter import HarnessWorkerAdapter


class FakeAgent:
    """Mimics nano_harness.HarnessAgent with dict-shaped stream events."""

    def __init__(self, events: list[dict], delay: float = 0.0, **config) -> None:
        self._events = events
        self._delay = delay
        self.config = config
        self.cancelled = False
        self.prompt: str | None = None

    def cancel(self) -> None:
        self.cancelled = True

    async def stream_events(self, prompt: str):
        self.prompt = prompt
        for event in self._events:
            if self._delay:
                await asyncio.sleep(self._delay)
            if self.cancelled:
                yield {"type": "error", "message": "cancelled"}
                return
            yield event


@pytest.fixture
async def store(tmp_path: Path):
    s = SqliteStateStore(db_path=tmp_path / "state.db", workspace_root=tmp_path / "ws")
    await s.init()
    yield s
    await s.aclose()


def _task(tmp_path: Path) -> Task:
    return Task(goal="test goal", workspace_dir=str(tmp_path / "task-ws"))


def test_build_agent_config_maps_profile(tmp_path: Path, store: SqliteStateStore) -> None:
    adapter = HarnessWorkerAdapter(store)
    profile = WorkerProfile(
        role="coder",
        description="d",
        model="gpt-test",
        skills=["s1"],
        mcp_servers=["m1"],
        sandbox=SandboxType.DOCKER,
    )
    config = adapter.build_agent_config(_task(tmp_path), Step(title="t", goal="g"), profile)
    assert config["model"] == "gpt-test"
    assert config["skills"] == ["s1"]
    assert config["mcp_servers"] == ["m1"]
    assert config["conversation_mode"] == "craft"
    assert config["sandbox_backend"] == "docker_sandbox"
    assert config["workspace_dir"] == str(tmp_path / "task-ws")


def test_docker_sandbox_enforced_without_debug_flag(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    profile = WorkerProfile(role="coder", description="d", sandbox=SandboxType.BWRAP)
    adapter = HarnessWorkerAdapter(store)
    config = adapter.build_agent_config(_task(tmp_path), Step(title="t", goal="g"), profile)
    assert config["sandbox_backend"] == "docker_sandbox"

    debug_adapter = HarnessWorkerAdapter(store, allow_local_sandbox=True)
    config = debug_adapter.build_agent_config(_task(tmp_path), Step(title="t", goal="g"), profile)
    assert config["sandbox_backend"] == "bwrap_shell"


async def test_run_step_normalizes_events(tmp_path: Path, store: SqliteStateStore) -> None:
    native = [
        {"type": "token", "text": "hello"},
        {"type": "tool_call", "tool": "shell", "args": {"cmd": "ls"}},
        {"type": "tool_result", "tool": "shell", "output": "ok"},
        {"type": "hitl_interrupt", "tool": "rm", "args": {"path": "/x"}},
        {"type": "result", "summary": "done"},
    ]
    created: list[FakeAgent] = []

    def factory(**config) -> FakeAgent:
        agent = FakeAgent(native, **config)
        created.append(agent)
        return agent

    adapter = HarnessWorkerAdapter(store, agent_factory=factory)
    task = _task(tmp_path)
    step = Step(title="t", goal="g")
    events = [e async for e in adapter.run_step(task, step, DEFAULT_PROFILES["coder"])]

    assert [e.event_type for e in events] == [
        "worker.token",
        "worker.tool_call",
        "worker.tool_result",
        "hitl.requested",
        "step.result",
    ]
    assert all(e.task_id == task.id and e.step_id == step.id for e in events)
    assert events[0].payload["text"] == "hello"
    assert "Task goal: test goal" in (created[0].prompt or "")


async def test_run_step_handles_object_events(tmp_path: Path, store: SqliteStateStore) -> None:
    class ObjEvent:
        def __init__(self, type: str, data: dict) -> None:
            self.type = type
            self.data = data

    def factory(**config) -> FakeAgent:
        return FakeAgent([ObjEvent("token", {"text": "hi"})], **config)  # type: ignore[list-item]

    adapter = HarnessWorkerAdapter(store, agent_factory=factory)
    events = [
        e
        async for e in adapter.run_step(
            _task(tmp_path), Step(title="t", goal="g"), DEFAULT_PROFILES["coder"]
        )
    ]
    assert events[0].event_type == "worker.token"
    assert events[0].payload == {"text": "hi"}


async def test_cancel_flag_triggers_agent_cancel(tmp_path: Path, store: SqliteStateStore) -> None:
    def factory(**config) -> FakeAgent:
        return FakeAgent([{"type": "token", "text": f"t{i}"} for i in range(50)], delay=0.05, **config)

    agents: list[FakeAgent] = []
    original_factory = factory

    def tracking_factory(**config) -> FakeAgent:
        agent = original_factory(**config)
        agents.append(agent)
        return agent

    adapter = HarnessWorkerAdapter(store, agent_factory=tracking_factory)
    task = _task(tmp_path)

    async def cancel_soon() -> None:
        await asyncio.sleep(0.12)
        await store.request_cancel(task.id)

    cancel_task = asyncio.create_task(cancel_soon())
    events = [
        e
        async for e in adapter.run_step(task, Step(title="t", goal="g"), DEFAULT_PROFILES["coder"])
    ]
    await cancel_task

    assert agents[0].cancelled
    assert len(events) < 50
    assert events[-1].event_type == "worker.error"


async def test_missing_harness_raises_clear_error(tmp_path: Path, store: SqliteStateStore) -> None:
    adapter = HarnessWorkerAdapter(store)
    with pytest.raises(RuntimeError, match="nano-harness"):
        adapter._create_agent({})

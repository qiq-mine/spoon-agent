"""Unit tests for HarnessWorkerAdapter against the real nano-harness contract.

Fakes mimic `HarnessAgent.stream` / `resume_hitl` / `cancel` exactly: both
stream methods are async generator functions (called, not awaited) and
`cancel` takes the thread id. Two tests additionally build a real
`HarnessAgentConfig` and check `SandboxType` against nano-harness'
`_BUILTIN_TYPES`, so a field rename upstream fails here instead of at runtime.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from spoon_agent.config.profiles import (
    DEFAULT_PROFILES,
    ModelEndpoint,
    SandboxType,
    WorkerProfile,
    docker_backend_spec,
)
from spoon_agent.models.domain import Step, Task
from spoon_agent.state.sqlite import SqliteStateStore
from spoon_agent.worker.harness_adapter import (
    HarnessWorkerAdapter,
    harness_config_kwargs,
    normalize_chunk,
    thread_id_for,
)


class FakeAgent:
    """Mimics nano_harness.HarnessAgent: dict chunks, thread-scoped control."""

    def __init__(
        self,
        chunks: list[Any],
        *,
        delay: float = 0.0,
        resumed: list[Any] | None = None,
        **config: Any,
    ) -> None:
        self._chunks = chunks
        self._delay = delay
        self._resumed = resumed or []
        self.config = config
        self.requests: list[dict[str, Any]] = []
        self.cancelled_threads: list[str] = []
        self.resume_calls: list[tuple[str, list[dict[str, Any]]]] = []
        self._stopped = False

    def cancel(self, thread_id: str) -> None:
        self.cancelled_threads.append(thread_id)
        self._stopped = True

    async def stream(self, request: dict[str, Any]):
        self.requests.append(request)
        for chunk in self._chunks:
            if self._delay:
                await asyncio.sleep(self._delay)
            if self._stopped:
                return
            yield chunk

    async def resume_hitl(self, thread_id: str, decisions: list[dict[str, Any]], **_: Any):
        self.resume_calls.append((thread_id, decisions))
        # Each resume produces its own continuation, then nothing further.
        chunks, self._resumed = self._resumed, []
        for chunk in chunks:
            yield chunk


@pytest.fixture
async def store(tmp_path: Path):
    s = SqliteStateStore(db_path=tmp_path / "state.db", workspace_root=tmp_path / "ws")
    await s.init()
    yield s
    await s.aclose()


def _task(tmp_path: Path) -> Task:
    return Task(goal="test goal", workspace_dir=str(tmp_path / "task-ws"))


def _adapter(store: SqliteStateStore, agent: FakeAgent, **kwargs: Any) -> HarnessWorkerAdapter:
    return HarnessWorkerAdapter(store, agent_factory=lambda **cfg: agent, **kwargs)


async def _run(adapter: HarnessWorkerAdapter, task: Task, step: Step, **kwargs: Any):
    return [e async for e in adapter.run_step(task, step, DEFAULT_PROFILES["coder"], **kwargs)]


# --------------------------------------------------------------------------
# Config / request mapping
# --------------------------------------------------------------------------


def test_build_agent_config_only_uses_real_harness_fields(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    adapter = HarnessWorkerAdapter(store)
    profile = WorkerProfile(
        role="coder",
        description="d",
        model="spoon/gpt-test",
        skills=["s1"],
        mcp_servers=["m1"],
        sandbox=SandboxType.DOCKER,
        allow_network=False,
    )
    config = adapter.build_agent_config(_task(tmp_path), Step(title="t", goal="g"), profile)

    assert config["name"] == "spoon-coder"
    assert config["workspace_dir"] == str(tmp_path / "task-ws")
    assert config["backend"] == docker_backend_spec(str(tmp_path / "task-ws"))
    # Per-invocation concerns belong to ChatRequest, not HarnessAgentConfig.
    assert not {"model", "skills", "mcp_servers", "conversation_mode"} & set(config)


def test_docker_backend_binds_the_host_workspace(tmp_path: Path) -> None:
    """Worker output must survive on the host: artifacts and the verifier read it there."""
    workspace = tmp_path / "task-ws"
    resolved = str(workspace.resolve())
    spec = docker_backend_spec(str(workspace), allow_network=True)
    assert spec["type"] == "docker"
    assert spec["allow_network"] is True
    # The bind target must equal DockerSandbox' in-container workspace root,
    # which is the resolved workspace path.
    assert spec["volumes"] == {resolved: {"bind": resolved, "mode": "rw"}}


def test_docker_backend_names_one_persistent_sandbox_per_workspace(tmp_path: Path) -> None:
    """Worker steps and acceptance commands must land in the same container."""
    workspace = str(tmp_path / "ws")
    first = docker_backend_spec(workspace)
    second = docker_backend_spec(workspace, allow_network=True)
    assert first["sandbox_scope"] == second["sandbox_scope"] == "fixed"
    assert first["sandbox_id"] == second["sandbox_id"]
    assert first["sandbox_id"].startswith("spoon_ws_")
    assert docker_backend_spec(str(tmp_path / "other"))["sandbox_id"] != first["sandbox_id"]


def test_endpoint_becomes_provider_and_default_model(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    endpoint = ModelEndpoint(base_url="https://llm.test/v1", api_key="k", model="m1")
    adapter = HarnessWorkerAdapter(store, endpoint=endpoint)
    config = adapter.build_agent_config(_task(tmp_path), Step(title="t", goal="g"),
                                       DEFAULT_PROFILES["coder"])
    assert config["default_model"] == "spoon/m1"
    assert config["providers"] == [
        {
            "id": "spoon",
            "base_url": "https://llm.test/v1",
            "api_key": "k",
            "models": [{"id": "m1"}],
        }
    ]


def test_agent_config_constructs_a_real_harness_config(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    nano = pytest.importorskip("nano_harness")
    endpoint = ModelEndpoint(base_url="https://llm.test/v1", api_key="k", model="m1")
    adapter = HarnessWorkerAdapter(store, endpoint=endpoint)
    config = adapter.build_agent_config(_task(tmp_path), Step(title="t", goal="g"),
                                       DEFAULT_PROFILES["coder"])

    real = nano.HarnessAgentConfig(**harness_config_kwargs(nano, config))
    assert real.name == "spoon-coder"
    assert str(real.workspace_dir) == str(tmp_path / "task-ws")
    assert real.backend == docker_backend_spec(str(tmp_path / "task-ws"), allow_network=True)
    assert real.default_model == "spoon/m1"
    assert real.providers[0].models[0].id == "m1"


def test_sandbox_types_are_accepted_backend_specs() -> None:
    backends = pytest.importorskip("nano_harness.backends")
    assert {sandbox.value for sandbox in SandboxType} <= set(backends._BUILTIN_TYPES)


def test_docker_sandbox_enforced_without_debug_flag(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    profile = WorkerProfile(role="coder", description="d", sandbox=SandboxType.LOCAL_SHELL)
    step = Step(title="t", goal="g")

    config = HarnessWorkerAdapter(store).build_agent_config(_task(tmp_path), step, profile)
    assert config["backend"] == docker_backend_spec(
        str(tmp_path / "task-ws"), allow_network=True
    )

    debug = HarnessWorkerAdapter(store, allow_local_sandbox=True)
    assert debug.build_agent_config(_task(tmp_path), step, profile)["backend"] == "local_shell"


def test_build_request_carries_per_invocation_fields(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    profile = WorkerProfile(
        role="coder", description="d", model="spoon/gpt-test",
        skills=["s1"], mcp_servers=["m1"], conversation_mode="chat",
    )
    task, step = _task(tmp_path), Step(title="t", goal="g")
    request = HarnessWorkerAdapter(store).build_request(task, step, profile, "upstream output")

    assert request["thread_id"] == thread_id_for(task, step) == f"{task.id}:{step.id}"
    assert request["conversation_mode"] == "chat"
    assert request["model"] == "spoon/gpt-test"
    assert request["skills"] == ["s1"]
    assert request["mcp_servers"] == ["m1"]
    assert request["source"] == "spoon-agent"
    assert "Task goal: test goal" in request["messages"]
    assert "Context from upstream steps:\nupstream output" in request["messages"]


# --------------------------------------------------------------------------
# Stream normalization
# --------------------------------------------------------------------------


def test_normalize_chunk_maps_content_to_text() -> None:
    assert normalize_chunk({"type": "token", "content": "hi", "node": "agent"}) == (
        "token", {"text": "hi", "node": "agent"}
    )

    class ObjChunk:
        type = "tool_result"
        data = {"output": "ok"}

    assert normalize_chunk(ObjChunk()) == ("tool_result", {"output": "ok"})
    assert normalize_chunk({"nope": 1}) == ("unknown", {"nope": 1})


async def test_run_step_maps_every_native_event_type(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    agent = FakeAgent([
        {"type": "token", "content": "hello", "node": "agent"},
        {"type": "reasoning", "content": "thinking"},
        {"type": "tool_call_chunk", "tool": "shell", "args": {"cmd": "ls"}},
        {"type": "tool_result", "tool": "shell", "output": "ok"},
        {"type": "usage", "input_tokens": 3, "output_tokens": 4},
        {"type": "custom", "name": "progress", "value": 0.5},
        {"type": "something_new", "detail": "x"},
    ])
    task, step = _task(tmp_path), Step(title="t", goal="g")
    events = await _run(_adapter(store, agent), task, step)

    assert [e.event_type for e in events] == [
        "worker.token", "worker.reasoning", "worker.tool_call", "worker.tool_result",
        "worker.usage", "worker.custom", "worker.something_new",
    ]
    assert all(e.task_id == task.id and e.step_id == step.id for e in events)
    assert events[0].payload == {"text": "hello", "node": "agent"}
    assert agent.requests[0]["thread_id"] == thread_id_for(task, step)
    assert "Task goal: test goal" in agent.requests[0]["messages"]


async def test_graph_state_events_are_not_published(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    """Nothing consumes them and they carry the entire message history."""
    agent = FakeAgent([
        {"type": "state_snapshot", "data": {"messages": ["a", "b"]}},
        {"type": "token", "content": "kept"},
        {"type": "state_update", "node": "Middleware", "data": None},
    ])
    events = await _run(_adapter(store, agent), _task(tmp_path), Step(title="t", goal="g"))
    assert [e.event_type for e in events] == ["worker.token"]


async def test_payloads_survive_the_json_event_bus(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    """Regression: langchain message objects in a payload used to fail the step."""

    class Message:
        type = "human"

        def __init__(self, content: Any) -> None:
            self.content = content

    agent = FakeAgent([
        {
            "type": "tool_result",
            "tool": "write_file",
            "messages": [Message("Task goal: ..."), Message([{"type": "text", "text": "hi"}])],
            "meta": {"path": Path("/tmp/x"), "count": 2},
        },
    ])
    events = await _run(_adapter(store, agent), _task(tmp_path), Step(title="t", goal="g"))

    payload = events[0].payload
    assert json.loads(json.dumps(payload)) == payload
    assert payload["messages"] == [
        {"type": "human", "content": "Task goal: ..."},
        {"type": "human", "content": [{"type": "text", "text": "hi"}]},
    ]
    assert payload["meta"]["count"] == 2
    assert payload["tool"] == "write_file"


async def test_run_step_handles_object_chunks(tmp_path: Path, store: SqliteStateStore) -> None:
    class ObjChunk:
        type = "token"
        data = {"text": "hi"}

    events = await _run(_adapter(store, FakeAgent([ObjChunk()])), _task(tmp_path),
                        Step(title="t", goal="g"))
    assert events[0].event_type == "worker.token"
    assert events[0].payload == {"text": "hi"}


# --------------------------------------------------------------------------
# HITL
# --------------------------------------------------------------------------


async def test_hitl_required_is_resolved_then_stream_resumes(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    interrupt = {"type": "hitl_required", "tool": "shell", "args": {"cmd": "rm -rf build"}}
    agent = FakeAgent(
        [{"type": "token", "content": "working"}, interrupt],
        resumed=[{"type": "token", "content": "resumed"}],
    )
    seen: list[tuple[str, str | None, dict[str, Any]]] = []

    async def handler(task_id: str, step_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        seen.append((task_id, step_id, payload))
        return {"action": "approve", "note": "go"}

    task, step = _task(tmp_path), Step(title="t", goal="g")
    events = await _run(_adapter(store, agent, hitl_handler=handler), task, step)

    assert [e.event_type for e in events] == [
        "worker.token", "worker.hitl_waiting", "worker.hitl_resolved", "worker.token",
    ]
    tokens = [e.payload["text"] for e in events if e.event_type == "worker.token"]
    assert tokens == ["working", "resumed"]
    assert events[1].payload == {"tool": "shell", "args": {"cmd": "rm -rf build"}}
    assert events[2].payload == {"decision": {"action": "approve", "note": "go"}}
    assert seen == [(task.id, step.id, {"tool": "shell", "args": {"cmd": "rm -rf build"}})]
    assert agent.resume_calls == [
        (thread_id_for(task, step), [{"action": "approve", "note": "go"}])
    ]


async def test_nested_hitl_interrupts_are_all_resolved(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    class NestedAgent(FakeAgent):
        """hitl_required terminates its stream, as in the real HarnessAgent."""

        async def stream(self, request: dict[str, Any]):
            self.requests.append(request)
            yield {"type": "hitl_required", "tool": "a"}

        async def resume_hitl(self, thread_id: str, decisions: list[dict[str, Any]], **_: Any):
            self.resume_calls.append((thread_id, decisions))
            if len(self.resume_calls) == 1:
                yield {"type": "hitl_required", "tool": "b"}
            else:
                yield {"type": "token", "content": "done"}

    agent = NestedAgent([])
    approvals = [{"action": "approve", "i": 1}, {"action": "approve", "i": 2}]

    async def handler(*_: Any) -> dict[str, Any]:
        return approvals.pop(0)

    events = await _run(_adapter(store, agent, hitl_handler=handler), _task(tmp_path),
                        Step(title="t", goal="g"))
    assert [e.event_type for e in events] == [
        "worker.hitl_waiting", "worker.hitl_resolved",
        "worker.hitl_waiting", "worker.hitl_resolved", "worker.token",
    ]
    assert [d[1][0]["i"] for d in agent.resume_calls] == [1, 2]
    assert approvals == []


async def test_hitl_rejection_cancels_the_thread(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    agent = FakeAgent(
        [{"type": "token", "content": "working"}, {"type": "hitl_required", "tool": "shell"}],
        resumed=[{"type": "token", "content": "must not run"}],
    )

    async def handler(*_: Any) -> dict[str, Any]:
        return {"action": "reject"}

    task, step = _task(tmp_path), Step(title="t", goal="g")
    events = await _run(_adapter(store, agent, hitl_handler=handler), task, step)

    assert events[-1].event_type == "worker.error"
    assert events[-1].payload["message"] == "rejected by user via HITL"
    assert agent.cancelled_threads == [thread_id_for(task, step)]
    assert agent.resume_calls == []


async def test_hitl_without_handler_fails_closed(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    agent = FakeAgent([{"type": "hitl_required", "tool": "shell"}])
    events = await _run(_adapter(store, agent), _task(tmp_path), Step(title="t", goal="g"))

    assert [e.event_type for e in events] == ["worker.error"]
    assert "no HITL handler" in events[0].payload["message"]
    assert agent.resume_calls == []


# --------------------------------------------------------------------------
# Cancellation
# --------------------------------------------------------------------------


async def test_cancel_flag_calls_agent_cancel_with_thread_id(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    agent = FakeAgent([{"type": "token", "content": f"t{i}"} for i in range(50)], delay=0.02)
    adapter = _adapter(store, agent)
    task, step = _task(tmp_path), Step(title="t", goal="g")

    async def cancel_soon() -> None:
        await asyncio.sleep(0.1)
        await store.request_cancel(task.id)

    cancel_task = asyncio.create_task(cancel_soon())
    events = await _run(adapter, task, step)
    await cancel_task

    assert agent.cancelled_threads == [thread_id_for(task, step)]
    assert len(events) < 50
    assert events[-1].event_type == "worker.error"
    assert events[-1].payload["message"] == "cancelled by user"


async def test_abandoning_the_stream_stops_the_agent(
    tmp_path: Path, store: SqliteStateStore
) -> None:
    """A step timeout closes the stream; the sandboxed agent must not keep running."""
    agent = FakeAgent([{"type": "token", "content": f"t{i}"} for i in range(50)], delay=0.02)
    task, step = _task(tmp_path), Step(title="t", goal="g")
    stream = _adapter(store, agent).run_step(task, step, DEFAULT_PROFILES["coder"])

    seen = 0
    async for _ in stream:
        seen += 1
        if seen == 2:
            break
    await stream.aclose()

    assert agent.cancelled_threads == [thread_id_for(task, step)]


async def test_cancel_poller_does_not_leak(tmp_path: Path, store: SqliteStateStore) -> None:
    agent = FakeAgent([{"type": "token", "content": "x"}])
    before = {t for t in asyncio.all_tasks() if not t.done()}
    await _run(_adapter(store, agent), _task(tmp_path), Step(title="t", goal="g"))
    await asyncio.sleep(0)
    assert {t for t in asyncio.all_tasks() if not t.done()} <= before


# --------------------------------------------------------------------------
# Missing dependency
# --------------------------------------------------------------------------


def test_missing_harness_raises_clear_error(
    store: SqliteStateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "nano_harness", None)
    with pytest.raises(RuntimeError, match="nano-harness is not installed"):
        HarnessWorkerAdapter(store)._create_agent({})

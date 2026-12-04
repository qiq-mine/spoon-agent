"""Adapter bridging spoon-agent steps to nano-harness HarnessAgent execution.

The adapter maps a WorkerProfile onto `HarnessAgentConfig` plus a per-call
`ChatRequest`, enforces the docker backend (a debug-only escape hatch allows
downgrading), and normalizes native stream chunks into unified
`spoon_agent.models.Event` objects. Cancellation is cooperative: a poller
watches `StateStore.is_cancelled` and calls `HarnessAgent.cancel(thread_id)`.

Field and method names here mirror nano-harness exactly; `tests/unit/
test_harness_adapter.py` constructs a real `HarnessAgentConfig` from
`build_agent_config` output so the mapping cannot drift silently.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from typing import Any

from spoon_agent.config.profiles import (
    ModelEndpoint,
    SandboxType,
    WorkerProfile,
    docker_backend_spec,
    tools_disabled_for,
)
from spoon_agent.models.domain import Event, Step, Task
from spoon_agent.state.base import StateStore
from spoon_agent.worker.runner import HITL_RESOLVED_EVENT, HITL_WAITING_EVENT

# nano-harness `AgentEventType` values (protocols/langgraph.py) mapped onto the
# unified spoon-agent event vocabulary. `hitl_required` is handled separately
# because it suspends the worker rather than becoming a plain event.
EVENT_TYPE_MAP = {
    "token": "worker.token",
    "reasoning": "worker.reasoning",
    "tool_call_chunk": "worker.tool_call",
    "tool_result": "worker.tool_result",
    "usage": "worker.usage",
    "custom": "worker.custom",
}

# Graph-internal state. Nothing downstream consumes it and it carries the whole
# message history, so it stays inside the worker instead of flooding the bus.
DROPPED_CHUNK_TYPES = frozenset({"state_update", "state_snapshot"})

HITL_CHUNK_TYPE = "hitl_required"

CANCEL_POLL_INTERVAL_SECONDS = 0.5


def _load_harness() -> Any:
    """Import nano-harness lazily so the package works without it in tests."""
    try:
        import nano_harness  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError(
            "nano-harness is not installed; install it with the [docker] extra "
            "or inject a custom agent_factory for local debugging."
        ) from exc
    return nano_harness


def thread_id_for(task: Task, step: Step) -> str:
    """Stable thread id so cancel and HITL resume can target a running step."""
    return f"{task.id}:{step.id}"


def normalize_chunk(chunk: Any) -> tuple[str, dict[str, Any]]:
    """Extract (type, payload) from a nano-harness stream chunk.

    Streamed text arrives under `content`; spoon-agent events expose it as
    `text`, which is what the SSE consumers and the DAG scheduler read.
    """
    if isinstance(chunk, dict):
        etype = str(chunk.get("type", "unknown"))
        data = {k: v for k, v in chunk.items() if k != "type"}
    else:
        etype = str(getattr(chunk, "type", "unknown"))
        raw = getattr(chunk, "data", None)
        data = dict(raw) if isinstance(raw, dict) else {}
    if "content" in data and "text" not in data:
        data["text"] = data.pop("content")
    return etype, data


def json_safe(value: Any) -> Any:
    """Recursively turn a chunk payload into JSON-serializable data.

    nano-harness payloads can carry langchain message objects and other runtime
    objects, while the event bus publishes with `json.dumps`. Passing such a
    payload through used to fail the step instead of reporting it.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    content = getattr(value, "content", None)
    if content is not None:
        # langchain messages: keep the role and the text, drop the object.
        return {
            "type": str(getattr(value, "type", type(value).__name__)),
            "content": json_safe(content),
        }
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return json_safe(dump())
    return str(value)


def harness_config_kwargs(harness: Any, config: dict[str, Any]) -> dict[str, Any]:
    """Turn plain-dict provider specs into nano-harness config objects.

    `build_agent_config` stays JSON-shaped so it can be asserted on (and logged)
    without importing nano-harness; this is the single place that crosses over.
    """
    kwargs = dict(config)
    providers = kwargs.get("providers")
    if providers:
        kwargs["providers"] = [
            harness.ProviderConfig(
                id=p["id"],
                base_url=p["base_url"],
                api_key=p["api_key"],
                models=[harness.ModelConfig(id=m["id"]) for m in p.get("models", [])],
            )
            for p in providers
        ]
    return kwargs


class HarnessWorkerAdapter:
    """WorkerRunner implementation executing steps through nano-harness."""

    def __init__(
        self,
        state_store: StateStore,
        *,
        endpoint: ModelEndpoint | None = None,
        agent_factory: Callable[..., Any] | None = None,
        allow_local_sandbox: bool = False,
        hitl_handler: Callable[[str, str | None, dict[str, Any]], Any] | None = None,
    ) -> None:
        self._state = state_store
        self._endpoint = endpoint
        self._agent_factory = agent_factory
        self._allow_local_sandbox = allow_local_sandbox
        self._hitl_handler = hitl_handler

    def resolve_sandbox(self, profile: WorkerProfile) -> SandboxType:
        """Force the docker backend unless local execution was explicitly allowed."""
        if profile.sandbox != SandboxType.DOCKER and not self._allow_local_sandbox:
            return SandboxType.DOCKER
        return profile.sandbox

    def build_agent_config(self, task: Task, step: Step, profile: WorkerProfile) -> dict[str, Any]:
        """Build `HarnessAgentConfig` kwargs for one step.

        Only real HarnessAgentConfig fields are produced. Per-invocation
        concerns (skills, MCP servers, conversation mode, model override)
        belong to ChatRequest and are built by `build_request`.
        """
        sandbox = self.resolve_sandbox(profile)
        if sandbox == SandboxType.DOCKER:
            backend: Any = docker_backend_spec(
                task.workspace_dir, allow_network=profile.allow_network
            )
        else:
            backend = sandbox.value

        config: dict[str, Any] = {
            "name": f"spoon-{profile.role}",
            "workspace_dir": task.workspace_dir,
            "backend": backend,
        }
        if self._endpoint is not None:
            config["providers"] = [
                {
                    "id": self._endpoint.provider_id,
                    "base_url": self._endpoint.base_url,
                    "api_key": self._endpoint.api_key,
                    "models": [{"id": self._endpoint.model}],
                }
            ]
            config["default_model"] = self._endpoint.model_ref
        disabled = tools_disabled_for(profile)
        if disabled:
            # HarnessAgentConfig.tools_disabled is what ToolsFilterMiddleware
            # strips before each model call. conversation_mode=ask (critic)
            # additionally rejects any tool that is not on the read-only list.
            config["tools_disabled"] = sorted(disabled)
        return config

    def build_request(
        self, task: Task, step: Step, profile: WorkerProfile, context: str = ""
    ) -> dict[str, Any]:
        """Build `ChatRequest` kwargs for one step."""
        request: dict[str, Any] = {
            "messages": self.build_prompt(task, step, context),
            "thread_id": thread_id_for(task, step),
            "conversation_mode": profile.conversation_mode,
            "source": "spoon-agent",
        }
        if profile.skills:
            request["skills"] = list(profile.skills)
        if profile.mcp_servers:
            request["mcp_servers"] = list(profile.mcp_servers)
        if profile.model:
            # Must be a "<provider_id>/<model_id>" reference.
            request["model"] = profile.model
        return request

    def _create_agent(self, config: dict[str, Any]) -> Any:
        if self._agent_factory is not None:
            return self._agent_factory(**config)
        harness = _load_harness()
        return harness.HarnessAgent(
            harness.HarnessAgentConfig(**harness_config_kwargs(harness, config))
        )

    def build_prompt(self, task: Task, step: Step, context: str = "") -> str:
        parts = [f"Task goal: {task.goal}", f"Step: {step.title}", f"Step goal: {step.goal}"]
        if context:
            parts.append(f"Context from upstream steps:\n{context}")
        parts.append(
            "Complete the step inside your workspace. Summarize the outcome and list "
            "any files you produced."
        )
        return "\n\n".join(parts)

    async def run_step(
        self,
        task: Task,
        step: Step,
        profile: WorkerProfile,
        context: str = "",
    ) -> AsyncIterator[Event]:
        """Execute one step, yielding normalized events until completion or cancel."""
        agent = self._create_agent(self.build_agent_config(task, step, profile))
        request = self.build_request(task, step, profile, context)
        thread_id = str(request["thread_id"])

        cancel_poller = asyncio.create_task(self._poll_cancel(agent, task.id, thread_id))
        finished = False
        try:
            async for event in self._consume(agent, task, step, request, thread_id):
                yield event
            finished = True
        finally:
            if not finished:
                # A step timeout or a closing consumer abandons the stream; the
                # sandboxed agent keeps running unless it is stopped here.
                pending = self._stop_agent(agent, thread_id)
                if pending is not None:
                    pending.close()
            cancel_poller.cancel()
            with suppress(asyncio.CancelledError):
                await cancel_poller

    async def _consume(
        self, agent: Any, task: Task, step: Step, request: dict[str, Any], thread_id: str
    ) -> AsyncIterator[Event]:
        # `hitl_required` is the last chunk of the stream it appears in, so the
        # loop below can abandon that stream and continue from resume_hitl.
        stream: Any = agent.stream(request)
        while True:
            decision: dict[str, Any] | None = None
            async for chunk in stream:
                etype, data = normalize_chunk(chunk)
                if etype in DROPPED_CHUNK_TYPES:
                    continue
                data = json_safe(data)
                if etype != HITL_CHUNK_TYPE:
                    mapped = EVENT_TYPE_MAP.get(etype, f"worker.{etype}")
                    yield self._event(task, step, mapped, data)
                    continue
                # The coordinator publishes hitl.requested/hitl.resolved and blocks
                # until the user decides; the raw chunk is never forwarded.
                if self._hitl_handler is None:
                    yield self._event(
                        task, step, "worker.error",
                        {"message": "step needs human approval but no HITL handler is set"},
                    )
                    return
                # Markers let the scheduler stop the step timeout: waiting for a
                # human is not execution time and must not fail the step.
                yield self._event(task, step, HITL_WAITING_EVENT, data)
                decision = await self._hitl_handler(task.id, step.id, data)
                yield self._event(
                    task, step, HITL_RESOLVED_EVENT, {"decision": json_safe(decision)}
                )
                if str(decision.get("action")) == "reject":
                    agent.cancel(thread_id)
                    yield self._event(
                        task, step, "worker.error", {"message": "rejected by user via HITL"}
                    )
                    return
                break
            if decision is None:
                break
            # Close the paused stream so HarnessAgent releases its cancel event;
            # the resume config it stored is what resume_hitl replays from.
            await stream.aclose()
            stream = agent.resume_hitl(thread_id, [decision])

        if await self._state.is_cancelled(task.id):
            yield self._event(task, step, "worker.error", {"message": "cancelled by user"})

    def _event(self, task: Task, step: Step, event_type: str, payload: dict[str, Any]) -> Event:
        return Event(task_id=task.id, step_id=step.id, event_type=event_type, payload=payload)

    async def _poll_cancel(self, agent: Any, task_id: str, thread_id: str) -> None:
        while True:
            await asyncio.sleep(CANCEL_POLL_INTERVAL_SECONDS)
            if await self._state.is_cancelled(task_id):
                pending = self._stop_agent(agent, thread_id)
                if pending is not None:
                    await pending
                return

    @staticmethod
    def _stop_agent(agent: Any, thread_id: str) -> Any:
        """Call the agent's cancel hook, returning its awaitable if it has one.

        Generator teardown cannot await safely, so the caller decides what to do
        with the result instead of this helper.
        """
        cancel = getattr(agent, "cancel", None)
        if cancel is None:
            return None
        result = cancel(thread_id)
        return result if inspect.isawaitable(result) else None

"""Adapter bridging spoon-agent steps to nano-harness HarnessAgent execution.

The adapter maps a WorkerProfile onto nano-harness configuration, enforces the
docker_sandbox backend (a debug-only escape hatch allows downgrading), and
normalizes native harness events into unified `spoon_agent.models.Event`
objects. Cancellation is cooperative: a poller watches `StateStore.is_cancelled`
and invokes the harness cancel interface when a flag appears.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any, Callable

from spoon_agent.config.profiles import SandboxType, WorkerProfile
from spoon_agent.models.domain import Event, Step, Task
from spoon_agent.state.base import StateStore

# Mapping from nano-harness native event types to unified spoon-agent types.
EVENT_TYPE_MAP = {
    "token": "worker.token",
    "tool_call": "worker.tool_call",
    "tool_result": "worker.tool_result",
    "hitl_interrupt": "hitl.requested",
    "error": "worker.error",
    "result": "step.result",
    "message": "worker.message",
}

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


def _event_fields(raw: Any) -> tuple[str, dict[str, Any]]:
    """Extract (type, data) from a harness event whether dict- or object-shaped."""
    if isinstance(raw, dict):
        etype = str(raw.get("type", raw.get("event", "unknown")))
        data = {k: v for k, v in raw.items() if k not in ("type", "event")}
        return etype, data
    etype = str(getattr(raw, "type", getattr(raw, "event", "unknown")))
    data = getattr(raw, "data", None)
    if isinstance(data, dict):
        return etype, dict(data)
    if data is not None:
        return etype, {"data": data}
    return etype, {
        k: v for k, v in vars(raw).items() if k not in ("type", "event")
    } if hasattr(raw, "__dict__") else (etype, {})


class HarnessWorkerAdapter:
    """WorkerRunner implementation executing steps through nano-harness."""

    def __init__(
        self,
        state_store: StateStore,
        *,
        agent_factory: Callable[..., Any] | None = None,
        allow_local_sandbox: bool = False,
        hitl_handler: Callable[[str, str | None, dict[str, Any]], Any] | None = None,
    ) -> None:
        self._state = state_store
        self._agent_factory = agent_factory
        self._allow_local_sandbox = allow_local_sandbox
        self._hitl_handler = hitl_handler

    def build_agent_config(self, task: Task, step: Step, profile: WorkerProfile) -> dict[str, Any]:
        """Translate a WorkerProfile into nano-harness HarnessAgentConfig kwargs."""
        sandbox = profile.sandbox
        if sandbox != SandboxType.DOCKER and not self._allow_local_sandbox:
            sandbox = SandboxType.DOCKER
        return {
            "workspace_dir": task.workspace_dir,
            "model": profile.model,
            "skills": list(profile.skills),
            "mcp_servers": list(profile.mcp_servers),
            "conversation_mode": profile.conversation_mode,
            "sandbox_backend": sandbox.value,
            "allow_network": profile.allow_network,
            "require_hitl": profile.require_hitl,
        }

    def _create_agent(self, config: dict[str, Any]) -> Any:
        if self._agent_factory is not None:
            return self._agent_factory(**config)
        harness = _load_harness()
        agent_config = harness.HarnessAgentConfig(**config)
        return harness.HarnessAgent(agent_config)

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
        config = self.build_agent_config(task, step, profile)
        agent = self._create_agent(config)
        prompt = self.build_prompt(task, step, context)

        cancel_poller = asyncio.create_task(self._poll_cancel(agent, task.id))
        try:
            async for raw in agent.stream_events(prompt):
                etype, data = _event_fields(raw)
                if etype == "hitl_interrupt" and self._hitl_handler is not None:
                    # Coordinator publishes hitl.requested/hitl.resolved and
                    # blocks until the user decides; the raw interrupt is not
                    # forwarded to avoid duplicate events.
                    decision = await self._hitl_handler(task.id, step.id, data)
                    resume = getattr(agent, "resume", None)
                    if resume is not None:
                        result = resume(decision)
                        if inspect.isawaitable(result):
                            await result
                    if str(decision.get("action")) == "reject":
                        cancel = getattr(agent, "cancel", None)
                        if cancel is not None:
                            result = cancel()
                            if inspect.isawaitable(result):
                                await result
                        yield Event(
                            task_id=task.id,
                            step_id=step.id,
                            event_type="worker.error",
                            payload={"message": "rejected by user via HITL"},
                        )
                        return
                    continue
                yield Event(
                    task_id=task.id,
                    step_id=step.id,
                    event_type=EVENT_TYPE_MAP.get(etype, f"worker.{etype}"),
                    payload=data,
                )
        finally:
            cancel_poller.cancel()
            with suppress(asyncio.CancelledError):
                await cancel_poller

    async def _poll_cancel(self, agent: Any, task_id: str) -> None:
        while True:
            await asyncio.sleep(CANCEL_POLL_INTERVAL_SECONDS)
            if await self._state.is_cancelled(task_id):
                cancel = getattr(agent, "cancel", None)
                if cancel is not None:
                    result = cancel()
                    if inspect.isawaitable(result):
                        await result
                return

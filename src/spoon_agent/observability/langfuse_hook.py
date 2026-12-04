"""Optional Langfuse tracing aggregated per task_id.

Wraps any EventBus: `TracedEventBus` forwards publishes to Langfuse,
mapping task/step lifecycle events onto traces/spans and aggregating
worker.token output. No-ops cleanly when the langfuse package or
credentials are absent.

Written against langfuse 2.x (`client.trace()` / `trace.span()` /
`span.end()`); 3.x replaced these with `start_observation`, and because
every SDK call is guarded the tracer would fail silently on 3.x. The
`observability` extra pins the matching major version.
"""

from __future__ import annotations

import os
from contextlib import suppress
from typing import Any

from spoon_agent.models.domain import Event
from spoon_agent.state.base import EventBus

# Spans that have no terminal event of their own; they are closed when the
# task reaches a terminal state (or on shutdown).
_LONG_RUNNING_SPANS = frozenset({"step.started", "task.planning", "task.verifying"})
_STEP_TERMINAL_EVENTS = frozenset(
    {"step.completed", "step.failed", "step.cancelled", "step.timeout"}
)
_TASK_TERMINAL_EVENTS = frozenset({"task.completed", "task.failed", "task.cancelled"})
# The trace itself represents these; recording them again as events is noise.
_TRACE_ONLY_EVENTS = frozenset({"task.created", "task.started"})
_LEVEL_BY_EVENT = {
    "step.completed": "DEFAULT",
    "task.completed": "DEFAULT",
    "step.cancelled": "WARNING",
    "task.cancelled": "WARNING",
    "step.timeout": "ERROR",
    "step.failed": "ERROR",
    "task.failed": "ERROR",
}


class LangfuseTracer:
    """Aggregates per-task traces with per-step spans and token output."""

    def __init__(
        self,
        public_key: str | None = None,
        secret_key: str | None = None,
        host: str | None = None,
        *,
        client: Any = None,
    ) -> None:
        self._public_key = public_key or os.environ.get("LANGFUSE_PUBLIC_KEY")
        self._secret_key = secret_key or os.environ.get("LANGFUSE_SECRET_KEY")
        self._host = host or os.environ.get("LANGFUSE_HOST")
        self._client: Any = client
        self._traces: dict[str, Any] = {}
        self._spans: dict[tuple[str, str | None, str], Any] = {}
        # Worker tokens are folded into the output of the span that owns them
        # instead of becoming one span per token.
        self._tokens: dict[str, dict[str, list[str]]] = {}
        self._usage: dict[str, dict[str, int]] = {}
        self._goals: dict[str, str] = {}
        self.enabled = client is not None or bool(self._public_key and self._secret_key)

    def _ensure_client(self) -> Any:
        if self._client is None and self.enabled:
            try:
                from langfuse import Langfuse  # noqa: PLC0415

                self._client = Langfuse(
                    public_key=self._public_key,
                    secret_key=self._secret_key,
                    host=self._host,
                )
            except ImportError:
                self.enabled = False
        return self._client

    def observe(self, event: Event) -> None:
        """Translate a unified event into Langfuse trace/span operations."""
        client = self._ensure_client()
        if client is None:
            return
        try:
            self._observe(client, event)
        except Exception:  # noqa: BLE001 - tracing must never break execution
            pass

    def _observe(self, client: Any, event: Event) -> None:
        etype, payload = event.event_type, event.payload or {}
        trace = self._ensure_trace(client, event, payload)
        if etype == "worker.usage":
            self._add_usage(event.task_id, payload)

        if etype in _TRACE_ONLY_EVENTS:
            if payload.get("scenario") is not None:
                trace.update(metadata={"scenario": payload["scenario"]})
        elif etype in _STEP_TERMINAL_EVENTS:
            self._end_step_span(event, payload)
        elif etype in _TASK_TERMINAL_EVENTS:
            self._end_task(trace, event, payload)
        elif etype in _LONG_RUNNING_SPANS:
            key = (event.task_id, event.step_id, etype)
            if key not in self._spans:
                self._spans[key] = trace.span(
                    name=f"{etype}:{payload.get('title') or event.step_id or event.task_id}",
                    input=payload,
                    metadata={"role": payload.get("role"), "step_id": event.step_id},
                )
        elif etype == "worker.token":
            bucket = self._tokens.setdefault(event.task_id, {})
            bucket.setdefault(event.step_id or "task", []).append(str(payload.get("text", "")))
        else:
            # Artifacts, HITL, tool calls and retries are instantaneous: record
            # them as trace events rather than spans that never end.
            trace.event(
                name=etype,
                metadata={"step_id": event.step_id, **payload},
            )

    def _ensure_trace(self, client: Any, event: Event, payload: dict[str, Any]) -> Any:
        trace = self._traces.get(event.task_id)
        if trace is not None:
            self._remember_goal(event.task_id, trace, payload)
            return trace
        # Opened on the first event of a task rather than on task.started: the
        # gateway's task.created carries the goal and planning happens before
        # the run starts, and both would otherwise belong to no trace at all.
        goal = str(payload["goal"]) if payload.get("goal") else self._goals.get(event.task_id, "")
        if goal:
            self._goals[event.task_id] = goal
        trace = client.trace(
            id=event.task_id,
            name=f"task:{event.task_id}",
            input=goal or None,
            metadata={"scenario": payload.get("scenario")},
        )
        self._traces[event.task_id] = trace
        return trace

    def _remember_goal(self, task_id: str, trace: Any, payload: dict[str, Any]) -> None:
        """Fill in the trace input as soon as a goal shows up in any payload."""
        if self._goals.get(task_id) or not payload.get("goal"):
            return
        goal = str(payload["goal"])
        self._goals[task_id] = goal
        trace.update(input=goal)

    def _add_usage(self, task_id: str, payload: dict[str, Any]) -> None:
        """Aggregate the real token counts the worker reports per call."""
        usage = self._usage.setdefault(task_id, {"input": 0, "output": 0})
        for key, field in (("input", "input_tokens"), ("output", "output_tokens")):
            value = payload.get(field)
            if isinstance(value, int):
                usage[key] += value

    def _end_step_span(self, event: Event, payload: dict[str, Any]) -> None:
        span = self._spans.pop((event.task_id, event.step_id, "step.started"), None)
        if span is None:
            return
        tokens = self._tokens.get(event.task_id, {}).pop(event.step_id or "task", [])
        span.end(
            output=payload.get("summary") or "".join(tokens) or payload or None,
            level=_LEVEL_BY_EVENT.get(event.event_type, "DEFAULT"),
            status_message=str(payload["error"]) if payload.get("error") else None,
        )

    def _end_task(self, trace: Any, event: Event, payload: dict[str, Any]) -> None:
        # Planning/verifying spans and any step span orphaned by a crash have no
        # terminal event of their own; without this the trace stays open forever.
        for key in [k for k in self._spans if k[0] == event.task_id]:
            self._spans.pop(key).end(
                level="WARNING",
                status_message=f"still open at {event.event_type}",
            )
        self._tokens.pop(event.task_id, None)
        self._goals.pop(event.task_id, None)
        self._traces.pop(event.task_id, None)
        usage = self._usage.pop(event.task_id, None)
        output = payload.get("summary") or payload.get("error") or payload or None
        metadata: dict[str, Any] = {"status": event.event_type}
        if usage and any(usage.values()):
            metadata["tokens"] = usage
        trace.update(output=output, metadata=metadata)
        self.flush()

    def flush(self) -> None:
        with suppress(Exception):
            if self._client is not None:
                self._client.flush()

    def close(self) -> None:
        """End every open span and flush; called on gateway shutdown.

        A process that exits before its tasks reach a terminal state would
        otherwise drop the buffered spans entirely.
        """
        if self._client is None:
            return
        try:
            for key in list(self._spans):
                self._spans.pop(key).end(
                    level="WARNING", status_message="closed by gateway shutdown"
                )
            for task_id in list(self._traces):
                self._traces.pop(task_id).update(metadata={"status": "gateway shutdown"})
            self._tokens.clear()
            self._usage.clear()
            self._goals.clear()
            self._client.flush()
        except Exception:  # noqa: BLE001 - tracing must never break shutdown
            pass


class TracedEventBus:
    """EventBus decorator forwarding every published event to a tracer."""

    def __init__(self, inner: EventBus, tracer: LangfuseTracer) -> None:
        self._inner = inner
        self._tracer = tracer

    @property
    def tracer(self) -> LangfuseTracer:
        """Exposed so the gateway can flush pending spans on shutdown."""
        return self._tracer

    async def publish(self, event: Event) -> Event:
        published = await self._inner.publish(event)
        self._tracer.observe(published)
        return published

    def subscribe(self, task_id: str, after_seq: int = 0):
        return self._inner.subscribe(task_id, after_seq)

"""Optional Langfuse tracing aggregated per task_id.

Wraps any EventBus: `TracedEventBus` forwards publishes to Langfuse,
mapping task/step lifecycle events onto traces/spans and aggregating
token estimates from worker.token events. No-ops cleanly when the
langfuse package or credentials are absent.
"""

from __future__ import annotations

import os
from typing import Any

from spoon_agent.models.domain import Event
from spoon_agent.state.base import EventBus


class LangfuseTracer:
    """Aggregates per-task traces with per-step spans and token usage."""

    def __init__(
        self,
        public_key: str | None = None,
        secret_key: str | None = None,
        host: str | None = None,
    ) -> None:
        self._public_key = public_key or os.environ.get("LANGFUSE_PUBLIC_KEY")
        self._secret_key = secret_key or os.environ.get("LANGFUSE_SECRET_KEY")
        self._host = host or os.environ.get("LANGFUSE_HOST")
        self._client: Any = None
        self._traces: dict[str, Any] = {}
        self._spans: dict[tuple[str, str], Any] = {}
        self._tokens: dict[str, int] = {}
        self.enabled = bool(self._public_key and self._secret_key)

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
        if etype == "task.started":
            trace = client.trace(
                id=event.task_id,
                name=f"task:{event.task_id}",
                input=payload.get("goal"),
                metadata={"scenario": payload.get("scenario")},
            )
            self._traces[event.task_id] = trace
            self._tokens[event.task_id] = 0
        elif etype == "worker.token":
            text = str(payload.get("text", ""))
            self._tokens[event.task_id] = self._tokens.get(event.task_id, 0) + max(
                1, len(text) // 4
            )
        elif etype == "step.started" and event.step_id:
            trace = self._traces.get(event.task_id)
            if trace is not None:
                self._spans[(event.task_id, event.step_id)] = trace.span(
                    name=f"step:{payload.get('title', event.step_id)}",
                    input=payload,
                    metadata={"role": payload.get("role")},
                )
        elif etype in ("step.completed", "step.failed") and event.step_id:
            span = self._spans.pop((event.task_id, event.step_id), None)
            if span is not None:
                span.end(output=payload, level="DEFAULT" if etype.endswith("completed") else "ERROR")
        elif etype in ("task.completed", "task.failed", "task.cancelled"):
            trace = self._traces.pop(event.task_id, None)
            if trace is not None:
                trace.update(
                    output=payload,
                    metadata={"approx_tokens": self._tokens.pop(event.task_id, 0)},
                )
            client.flush()


class TracedEventBus:
    """EventBus decorator forwarding every published event to a tracer."""

    def __init__(self, inner: EventBus, tracer: LangfuseTracer) -> None:
        self._inner = inner
        self._tracer = tracer

    async def publish(self, event: Event) -> Event:
        published = await self._inner.publish(event)
        self._tracer.observe(published)
        return published

    def subscribe(self, task_id: str, after_seq: int = 0):
        return self._inner.subscribe(task_id, after_seq)

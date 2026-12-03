"""HITL (human-in-the-loop) suspend/resume coordination.

When a worker hits a high-risk operation the coordinator persists the pending
context, flips the task to `waiting_hitl`, publishes `hitl.requested` and
blocks the worker on a future. The gateway `/hitl` endpoint resolves the
future with approve/reject/edit, waking the worker to continue.
"""

from __future__ import annotations

import asyncio
from typing import Any

from spoon_agent.models.domain import Event, TaskStatus
from spoon_agent.state.base import EventBus, StateStore

VALID_ACTIONS = frozenset({"approve", "reject", "edit"})


def _new_request_id() -> str:
    from uuid import uuid4

    return f"hitl_{uuid4().hex[:12]}"


class HitlCoordinator:
    """Bridges worker HITL interrupts and gateway approval requests."""

    def __init__(self, state: StateStore, bus: EventBus) -> None:
        self._state = state
        self._bus = bus
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def request_decision(
        self, task_id: str, step_id: str | None, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Suspend until the user resolves the request; returns the decision."""
        request_id = str(payload.get("request_id") or _new_request_id())
        data = {**payload, "request_id": request_id, "task_id": task_id, "step_id": step_id}
        await self._state.save_hitl_request(request_id, task_id, step_id, data)

        task = await self._state.get_task(task_id)
        if task is not None and task.status not in (
            TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED
        ):
            task.status = TaskStatus.WAITING_HITL
            await self._state.save_task(task)

        await self._bus.publish(
            Event(task_id=task_id, step_id=step_id, event_type="hitl.requested", payload=data)
        )

        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            decision = await future
        finally:
            self._pending.pop(request_id, None)

        action = str(decision.get("action", "approve"))
        await self._state.resolve_hitl_request(request_id, action)

        task = await self._state.get_task(task_id)
        if task is not None and task.status == TaskStatus.WAITING_HITL:
            task.status = TaskStatus.RUNNING
            await self._state.save_task(task)

        await self._bus.publish(
            Event(
                task_id=task_id,
                step_id=step_id,
                event_type="hitl.resolved",
                payload={"request_id": request_id, **decision},
            )
        )
        return decision

    def resolve(self, request_id: str, decision: dict[str, Any]) -> bool:
        """Resolve a pending request; returns False when unknown or settled."""
        future = self._pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(decision)
        return True

    def has_pending(self, request_id: str) -> bool:
        return request_id in self._pending

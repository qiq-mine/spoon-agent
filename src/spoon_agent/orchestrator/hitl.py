"""HITL (human-in-the-loop) suspend/resume coordination.

When a worker hits a high-risk operation the coordinator persists the pending
context, flips the task to `waiting_hitl`, publishes `hitl.requested` and
blocks the worker. Decisions are written to the StateStore rather than handed
to an in-process future, so a request can be resolved by any API instance; the
in-process future only short-circuits the poll for same-instance latency. The
task returns to `running` once no pending request is left for it.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from spoon_agent.models.domain import Event, TaskStatus
from spoon_agent.orchestrator.brief import publish_task_brief
from spoon_agent.state.base import EventBus, StateStore

VALID_ACTIONS = frozenset({"approve", "reject", "edit"})
PENDING_STATUS = "pending"
HITL_POLL_INTERVAL_SECONDS = 0.5

TERMINAL_STATUSES = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)


def _new_request_id() -> str:
    from uuid import uuid4

    return f"hitl_{uuid4().hex[:12]}"


class HitlCoordinator:
    """Bridges worker HITL interrupts and gateway approval requests."""

    def __init__(
        self,
        state: StateStore,
        bus: EventBus,
        *,
        poll_interval: float = HITL_POLL_INTERVAL_SECONDS,
    ) -> None:
        self._state = state
        self._bus = bus
        self._poll_interval = poll_interval
        self._pending: dict[str, asyncio.Future[None]] = {}

    async def request_decision(
        self, task_id: str, step_id: str | None, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Suspend until the request is resolved; returns the stored decision."""
        request_id = str(payload.get("request_id") or _new_request_id())
        data = {**payload, "request_id": request_id, "task_id": task_id, "step_id": step_id}
        await self._state.save_hitl_request(request_id, task_id, step_id, data)

        task = await self._state.get_task(task_id)
        if task is not None and task.status not in TERMINAL_STATUSES:
            task.status = TaskStatus.WAITING_HITL
            await self._state.save_task(task)
            plan = await self._state.get_plan(task_id)
            await publish_task_brief(self._state, self._bus, task, plan)

        await self._bus.publish(
            Event(task_id=task_id, step_id=step_id, event_type="hitl.requested", payload=data)
        )

        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = waiter
        try:
            decision = await self._await_decision(request_id, waiter)
        finally:
            self._pending.pop(request_id, None)
            waiter.cancel()

        await self._resume_task(task_id)

        await self._bus.publish(
            Event(
                task_id=task_id,
                step_id=step_id,
                event_type="hitl.resolved",
                payload={"request_id": request_id, **decision},
            )
        )
        return decision

    async def _await_decision(
        self, request_id: str, waiter: asyncio.Future[None]
    ) -> dict[str, Any]:
        """Block until the stored request leaves `pending`, then read the decision.

        The store — not this process — is the source of truth, so a decision
        submitted to another API instance is picked up within one poll interval.
        """
        while True:
            row = await self._state.get_hitl_request(request_id)
            if row is None:
                raise RuntimeError(f"HITL request {request_id} vanished while waiting")
            if row["status"] != PENDING_STATUS:
                stored = (row.get("data") or {}).get("decision")
                if isinstance(stored, dict):
                    return dict(stored)
                return {"action": row["status"]}
            sleeper = asyncio.create_task(asyncio.sleep(self._poll_interval))
            try:
                await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                sleeper.cancel()
                with suppress(asyncio.CancelledError):
                    await sleeper

    async def resolve(self, task_id: str, request_id: str, decision: dict[str, Any]) -> bool:
        """Persist a decision; False when the request is unknown, settled or
        belongs to a different task."""
        row = await self._state.get_hitl_request(request_id)
        if row is None or row["task_id"] != task_id or row["status"] != PENDING_STATUS:
            return False
        await self._state.resolve_hitl_request(
            request_id, str(decision.get("action", "approve")), decision
        )
        waiter = self._pending.get(request_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(None)
        return True

    async def _resume_task(self, task_id: str) -> None:
        """Parallel steps can wait at once; the task stays `waiting_hitl` until
        the last of them is resolved."""
        if await self._state.count_pending_hitl(task_id):
            return
        task = await self._state.get_task(task_id)
        if task is not None and task.status == TaskStatus.WAITING_HITL:
            task.status = TaskStatus.RUNNING
            await self._state.save_task(task)

"""Minimal linear task runner for Phase 0 (single-step, no planner yet).

Executes one step per task through a WorkerRunner, publishing unified events
and persisting status transitions. Phase 1 replaces this with DAGScheduler
while keeping the same event contract.
"""

from __future__ import annotations

import asyncio

from spoon_agent.config.profiles import DEFAULT_PROFILES, WorkerProfile
from spoon_agent.models.domain import (
    Event,
    PlanGraph,
    Step,
    StepStatus,
    Task,
    TaskStatus,
)
from spoon_agent.orchestrator.brief import publish_task_brief
from spoon_agent.state.base import EventBus, StateStore
from spoon_agent.worker.runner import WorkerRunner
from spoon_agent.worker.sandbox import SandboxReclaimer

SCENARIO_ROLES = {
    "research": "researcher",
    "deep_research": "researcher",
    "code": "coder",
    "code_engineering": "coder",
    "general": "coder",
}

TERMINAL_EVENT_TYPES = frozenset({"task.completed", "task.failed", "task.cancelled"})


class LinearTaskRunner:
    """Runs a task as a single worker step with full event publication."""

    def __init__(
        self,
        state: StateStore,
        bus: EventBus,
        worker: WorkerRunner,
        profiles: dict[str, WorkerProfile] | None = None,
        sandbox: SandboxReclaimer | None = None,
    ) -> None:
        self._state = state
        self._bus = bus
        self._worker = worker
        self._profiles = profiles or DEFAULT_PROFILES
        self._sandbox = sandbox

    async def _reclaim(self, task: Task) -> None:
        if self._sandbox is not None:
            await self._sandbox.destroy_for_task(self._state, task)

    async def _publish(
        self, task_id: str, event_type: str, payload: dict | None = None, step_id: str | None = None
    ) -> Event:
        return await self._bus.publish(
            Event(task_id=task_id, step_id=step_id, event_type=event_type, payload=payload or {})
        )

    async def run(self, task: Task) -> None:
        role = SCENARIO_ROLES.get(task.scenario, "coder")
        step = Step(title=task.goal[:80], goal=task.goal, worker_role=role)
        plan = PlanGraph(task_id=task.id, steps=[step])

        task.status = TaskStatus.RUNNING
        await self._state.save_task(task)
        await self._state.save_plan(plan)
        await self._publish(
            task.id, "task.started", {"scenario": task.scenario, "goal": task.goal}
        )
        await self._publish(task.id, "step.started", {"title": step.title}, step_id=step.id)

        profile = self._profiles.get(role) or self._profiles["coder"]
        failed = False
        error: str | None = None
        try:
            async for event in self._worker.run_step(task, step, profile):
                await self._bus.publish(event)
                if event.event_type == "worker.error":
                    failed = True
                    error = str(event.payload.get("message", event.payload))
                if await self._state.is_cancelled(task.id):
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced as task.failed event
            failed = True
            error = f"{type(exc).__name__}: {exc}"

        if await self._state.is_cancelled(task.id):
            step.status = StepStatus.SKIPPED
            task.status = TaskStatus.CANCELLED
            await self._close(task, plan, "task.cancelled", step_id=step.id)
            return

        if failed:
            step.status = StepStatus.FAILED
            step.error = error
            task.status = TaskStatus.FAILED
            await self._publish(
                task.id, "step.failed", {"error": error}, step_id=step.id
            )
            await self._close(task, plan, "task.failed", {"error": error})
            return

        step.status = StepStatus.COMPLETED
        task.status = TaskStatus.COMPLETED
        await self._publish(task.id, "step.completed", {"title": step.title}, step_id=step.id)
        await self._close(task, plan, "task.completed")

    async def _close(
        self,
        task: Task,
        plan: PlanGraph,
        event_type: str,
        payload: dict | None = None,
        step_id: str | None = None,
    ) -> None:
        await self._state.save_plan(plan)
        await self._state.save_task(task)
        await publish_task_brief(self._state, self._bus, task, plan)
        await self._publish(task.id, event_type, payload or {}, step_id=step_id)
        await self._reclaim(task)

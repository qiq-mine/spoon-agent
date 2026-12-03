"""Core orchestrator contracts: Planner, Verifier, and DAG Scheduler."""

from __future__ import annotations

from typing import Protocol

from spoon_agent.models.domain import Artifact, PlanGraph, Step, Task


class Planner(Protocol):
    """Decomposes a high-level Task into an executable PlanGraph (DAG)."""

    async def plan(self, task: Task) -> PlanGraph: ...
    async def replan(self, task: Task, current: PlanGraph, failed_step: Step) -> PlanGraph: ...


class Verifier(Protocol):
    """Independently validates step outputs or final task deliverables."""

    async def verify_step(self, task: Task, step: Step, artifacts: list[Artifact]) -> bool: ...
    async def verify_task(self, task: Task, plan: PlanGraph, artifacts: list[Artifact]) -> bool: ...

"""Worker execution contract bridging spoon-agent steps to nano-harness."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from spoon_agent.config.profiles import WorkerProfile
from spoon_agent.models.domain import Event, Step, Task


class WorkerRunner(Protocol):
    """Executes a single PlanGraph Step inside an isolated sandbox."""

    def run_step(
        self,
        task: Task,
        step: Step,
        profile: WorkerProfile,
        context: str = "",
    ) -> AsyncIterator[Event]: ...

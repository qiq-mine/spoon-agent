"""Worker execution contract bridging spoon-agent steps to nano-harness."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from spoon_agent.config.profiles import WorkerProfile
from spoon_agent.models.domain import Event, Step, Task

# Bracket a HITL suspension inside a worker's event stream. The scheduler uses
# them to stop the step timeout while a human decides; they are not published to
# the event bus because the coordinator already publishes hitl.requested and
# hitl.resolved for the same moment.
HITL_WAITING_EVENT = "worker.hitl_waiting"
HITL_RESOLVED_EVENT = "worker.hitl_resolved"


class WorkerRunner(Protocol):
    """Executes a single PlanGraph Step inside an isolated sandbox."""

    def run_step(
        self,
        task: Task,
        step: Step,
        profile: WorkerProfile,
        context: str = "",
    ) -> AsyncIterator[Event]: ...

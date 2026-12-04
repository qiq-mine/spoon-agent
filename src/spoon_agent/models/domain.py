"""Core domain models for spoon-agent tasks, DAG plans, artifacts, and events."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class TaskStatus(StrEnum):
    """Lifecycle states of a top-level SuperAgent task."""

    PENDING = "pending"
    PLANNING = "planning"
    RUNNING = "running"
    WAITING_HITL = "waiting_hitl"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    """Lifecycle states of an individual step inside a PlanGraph."""

    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    WAITING_HITL = "waiting_hitl"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


# One ceiling for both the scheduler (when it asks for a replan) and the planner
# (when it refuses one). The count itself lives on the plan, not on either object.
DEFAULT_MAX_REPLANS = 1

# How long a running step may go without a worker event before the watchdog
# treats it as stalled. Distinct from Step.timeout_seconds, which bounds the
# whole step including productive work.
DEFAULT_STALL_TIMEOUT_SECONDS = 120

# Structured task brief written at a terminal or waiting-for-human status.
BRIEF_MIME_TYPE = "application/vnd.spoon.brief+json"


class Artifact(BaseModel):
    """Deliverable file or structured output produced by a step or task."""

    id: str = Field(default_factory=lambda: _new_id("art"))
    task_id: str
    step_id: str | None = None
    name: str
    path: str
    mime_type: str = "application/octet-stream"
    summary: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class Step(BaseModel):
    """A single executable node in a task's DAG plan."""

    id: str = Field(default_factory=lambda: _new_id("step"))
    title: str
    goal: str
    worker_role: str = "coder"
    depends_on: list[str] = Field(default_factory=list)
    status: StepStatus = StepStatus.PENDING
    timeout_seconds: int = 600
    stall_timeout_seconds: int = DEFAULT_STALL_TIMEOUT_SECONDS
    max_retries: int = 1
    retry_count: int = 0
    result_summary: str = ""
    error: str | None = None
    # When set, a failed review by this role (or by the verifier) rewinds this
    # step locally instead of replanning the whole graph.
    review_role: str | None = None
    max_review_rounds: int = 2
    review_round: int = 0
    revision_notes: str = ""


class PlanGraph(BaseModel):
    """Directed acyclic graph of steps for fulfilling a task."""

    task_id: str
    version: int = 1
    # Kept on the plan rather than on the planner: one planner instance serves
    # every task, so a counter there would leak budget across tasks.
    replans_used: int = 0
    steps: list[Step] = Field(default_factory=list)

    def ready_steps(self) -> list[Step]:
        """Return pending steps whose upstream dependencies have all completed."""
        completed_ids = {s.id for s in self.steps if s.status == StepStatus.COMPLETED}
        return [
            s
            for s in self.steps
            if s.status == StepStatus.PENDING and all(dep in completed_ids for dep in s.depends_on)
        ]

    def has_cycles(self) -> bool:
        """Validate that the step dependency graph is acyclic."""
        by_id = {s.id: s for s in self.steps}
        visiting: set[str] = set()
        visited: set[str] = set()

        def _dfs(node_id: str) -> bool:
            if node_id in visiting:
                return True
            if node_id in visited or node_id not in by_id:
                return False
            visiting.add(node_id)
            for dep in by_id[node_id].depends_on:
                if _dfs(dep):
                    return True
            visiting.remove(node_id)
            visited.add(node_id)
            return False

        return any(_dfs(s.id) for s in self.steps)


class Task(BaseModel):
    """Top-level user request managed by spoon-agent."""

    id: str = Field(default_factory=lambda: _new_id("task"))
    goal: str
    scenario: str = "general"
    workspace_dir: str | None = None
    status: TaskStatus = TaskStatus.PENDING
    metadata: dict[str, Any] = Field(default_factory=dict)
    # External conversation key (issue, PR, IM thread). Follow-ups with the
    # same key reuse the workspace instead of starting a new sandbox.
    ticket_key: str | None = None
    parent_task_id: str | None = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Event(BaseModel):
    """Unified event emitted by orchestrator and underlying nano-harness workers."""

    id: str = Field(default_factory=lambda: _new_id("evt"))
    seq: int = 0
    task_id: str
    step_id: str | None = None
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=_utcnow)

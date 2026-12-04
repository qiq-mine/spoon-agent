"""Task-level brief persisted when a task finishes or starts waiting on a person."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from spoon_agent.models.domain import (
    BRIEF_MIME_TYPE,
    Artifact,
    Event,
    PlanGraph,
    Task,
    TaskStatus,
)
from spoon_agent.state.base import EventBus, StateStore

logger = logging.getLogger(__name__)


async def publish_task_brief(
    state: StateStore,
    bus: EventBus | None,
    task: Task,
    plan: PlanGraph | None,
    *,
    usage: dict[str, Any] | None = None,
) -> Artifact | None:
    """Write `brief.json` into the task workspace and record it as an artifact.

    Failures are logged and swallowed: a brief is a convenience for the
    workbench, and must not turn a finished task into a failed one.
    """
    if task.status not in (
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.WAITING_HITL,
    ):
        return None
    workspace = (task.workspace_dir or "").strip()
    if not workspace:
        return None
    try:
        artifact = await _write(state, task, plan, usage or {})
    except Exception:
        logger.warning("task %s brief was not written", task.id, exc_info=True)
        return None
    if bus is not None:
        await bus.publish(
            Event(
                task_id=task.id,
                event_type="artifact.created",
                payload={
                    "artifact_id": artifact.id,
                    "name": artifact.name,
                    "path": artifact.path,
                },
            )
        )
    return artifact


async def _write(
    state: StateStore, task: Task, plan: PlanGraph | None, usage: dict[str, Any]
) -> Artifact:
    existing = await state.list_artifacts(task.id)
    deliverables = [item for item in existing if item.mime_type != BRIEF_MIME_TYPE]
    steps = plan.steps if plan is not None else []
    duration = max(0.0, (task.updated_at - task.created_at).total_seconds())
    body = {
        "task_id": task.id,
        "goal": task.goal,
        "status": str(task.status),
        "ticket_key": task.ticket_key,
        "parent_task_id": task.parent_task_id,
        "duration_seconds": duration,
        "token_usage": usage,
        "summary": [step.result_summary for step in steps if step.result_summary][:12],
        "artifacts": [
            {"id": item.id, "name": item.name, "path": item.path, "summary": item.summary}
            for item in deliverables
        ],
        "blockers": [step.error for step in steps if step.error],
    }
    path = Path(task.workspace_dir or "") / "brief.json"
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    artifact = Artifact(
        task_id=task.id,
        name="brief.json",
        path=str(path),
        mime_type=BRIEF_MIME_TYPE,
        summary=f"{task.status}: {task.goal[:160]}",
    )
    await state.save_artifact(artifact)
    return artifact

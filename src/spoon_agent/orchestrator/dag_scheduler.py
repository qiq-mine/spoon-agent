"""DAG scheduler: parallel step dispatch with timeout, retry and replan."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from pathlib import Path
from typing import Any

from spoon_agent.config.profiles import DEFAULT_PROFILES, WorkerProfile
from spoon_agent.models.domain import (
    DEFAULT_MAX_REPLANS,
    Artifact,
    Event,
    PlanGraph,
    Step,
    StepStatus,
    Task,
    TaskStatus,
)
from spoon_agent.orchestrator.base import Planner, Verifier
from spoon_agent.orchestrator.brief import publish_task_brief
from spoon_agent.orchestrator.planner import PlanningError
from spoon_agent.orchestrator.topologies import apply_review_rounds
from spoon_agent.orchestrator.verifier import clear_verification_failure, last_verification_failure
from spoon_agent.orchestrator.watchdog import DEFAULT_LOOP_LIMIT, StepWatch, stall_reason
from spoon_agent.state.base import EventBus, StateStore
from spoon_agent.worker.runner import (
    HITL_RESOLVED_EVENT,
    HITL_WAITING_EVENT,
    WorkerRunner,
)
from spoon_agent.worker.sandbox import SandboxReclaimer

# Downstream prompts get a short summary and artifact paths, not the file body.
_CONTEXT_SUMMARY_CHARS = 500


def _clip(text: str) -> str:
    cleaned = text.strip()
    if len(cleaned) <= _CONTEXT_SUMMARY_CHARS:
        return cleaned
    return cleaned[:_CONTEXT_SUMMARY_CHARS] + "…"


def _verification_payload(fallback: str) -> dict[str, Any]:
    """The failure event for a verifier that just said no.

    `verify_*` returns a bool, so on its own a rejection reaches the API as
    "verification failed" — no command, no exit code, no output. The verifier
    records what actually went wrong in this context; forwarding it means the
    reason is in `task.failed`/`step.failed` instead of only in server logs, and
    an infrastructure fault stays distinguishable from failing code.
    """
    failure = last_verification_failure()
    if failure is None:
        return {"error": fallback}
    return {"error": failure.reason, **failure.as_payload()}


class DAGScheduler:
    """Executes a PlanGraph, dispatching ready steps concurrently.

    Handles per-step timeout (`step.timeout_seconds`), retry budget
    (`step.max_retries`), upstream context propagation (result summaries and
    artifact lists injected into downstream prompts), verification hooks and
    local re-planning on exhausted failures.
    """

    def __init__(
        self,
        state: StateStore,
        bus: EventBus,
        worker: WorkerRunner,
        planner: Planner | None = None,
        verifier: Verifier | None = None,
        profiles: dict[str, WorkerProfile] | None = None,
        max_concurrency: int = 4,
        max_replans: int = DEFAULT_MAX_REPLANS,
        sandbox: SandboxReclaimer | None = None,
        loop_limit: int = DEFAULT_LOOP_LIMIT,
    ) -> None:
        self._state = state
        self._bus = bus
        self._worker = worker
        self._planner = planner
        self._verifier = verifier
        self._profiles = profiles or DEFAULT_PROFILES
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._max_replans = max_replans
        self._sandbox = sandbox
        self._loop_limit = loop_limit
        self._usage: dict[str, dict[str, int]] = {}

    async def _publish(
        self, task_id: str, event_type: str, payload: dict[str, Any] | None = None,
        step_id: str | None = None,
    ) -> Event:
        return await self._bus.publish(
            Event(task_id=task_id, step_id=step_id, event_type=event_type, payload=payload or {})
        )

    async def run(self, task: Task, plan: PlanGraph | None = None) -> TaskStatus:
        """Run a task to a terminal status, planning first when no plan given."""
        if plan is None:
            if self._planner is None:
                raise PlanningError("no plan provided and no planner configured")
            task.status = TaskStatus.PLANNING
            await self._state.save_task(task)
            await self._publish(task.id, "task.planning", {"goal": task.goal})
            plan = await self._planner.plan(task)

        task.status = TaskStatus.RUNNING
        await self._state.save_task(task)
        await self._state.save_plan(plan)
        await self._publish(
            task.id, "task.started", {"scenario": task.scenario, "goal": task.goal}
        )

        while True:
            if await self._state.is_cancelled(task.id):
                return await self._finish(task, plan, TaskStatus.CANCELLED, "task.cancelled")

            done = {
                s.id for s in plan.steps
                if s.status in (StepStatus.COMPLETED, StepStatus.SKIPPED)
            }
            if len(done) == len(plan.steps):
                if self._verifier is not None:
                    task.status = TaskStatus.VERIFYING
                    await self._state.save_task(task)
                    await self._publish(task.id, "task.verifying", {})
                    artifacts = await self._state.list_artifacts(task.id)
                    clear_verification_failure()
                    if not await self._verifier.verify_task(task, plan, artifacts):
                        return await self._finish(
                            task, plan, TaskStatus.FAILED, "task.failed",
                            _verification_payload("task-level verification failed"),
                        )
                return await self._finish(task, plan, TaskStatus.COMPLETED, "task.completed")

            ready = plan.ready_steps()
            if not ready:
                failed = next((s for s in plan.steps if s.status == StepStatus.FAILED), None)
                # plan.replans_used is the same counter LLMPlanner.replan checks
                # and increments, so scheduler and planner share one budget.
                if (
                    failed is not None
                    and self._planner is not None
                    and plan.replans_used < self._max_replans
                ):
                    await self._publish(
                        task.id, "task.replanning", {"failed_step": failed.id}, step_id=failed.id
                    )
                    try:
                        plan = await self._planner.replan(task, plan, failed)
                    except PlanningError as exc:
                        return await self._finish(
                            task, plan, TaskStatus.FAILED, "task.failed", {"error": str(exc)}
                        )
                    await self._state.save_plan(plan)
                    continue
                error = failed.error if failed else "plan stalled: unrunnable steps remain"
                return await self._finish(
                    task, plan, TaskStatus.FAILED, "task.failed", {"error": error}
                )

            results = await asyncio.gather(
                *(self._run_step_guarded(task, plan, step) for step in ready)
            )
            if await self._state.is_cancelled(task.id):
                # Before any retry bookkeeping: a cancelled step must not consume
                # its retry budget or be dispatched again.
                return await self._finish(task, plan, TaskStatus.CANCELLED, "task.cancelled")
            if apply_review_rounds(plan):
                # A failed review rewinds that pair only. It does not spend the
                # task replan budget and it does not retry the failed step.
                await self._state.save_plan(plan)
                continue
            for step in ready:
                if step.status == StepStatus.FAILED and step.retry_count < step.max_retries:
                    step.retry_count += 1
                    step.status = StepStatus.PENDING
                    step.error = None
                    await self._publish(
                        task.id, "step.retrying",
                        {"retry": step.retry_count, "max": step.max_retries}, step_id=step.id,
                    )
            await self._state.save_plan(plan)
            _ = results

    async def _run_step_guarded(self, task: Task, plan: PlanGraph, step: Step) -> None:
        async with self._semaphore:
            await self._run_step(task, plan, step)

    async def _run_step(self, task: Task, plan: PlanGraph, step: Step) -> None:
        step.status = StepStatus.RUNNING
        await self._state.save_plan(plan)
        await self._publish(
            task.id, "step.started", {"title": step.title, "role": step.worker_role},
            step_id=step.id,
        )
        profile = self._profiles.get(step.worker_role) or self._profiles["coder"]
        context = await self._build_context(task, plan, step)

        summaries: list[str] = []
        error: str | None = None
        loop = asyncio.get_running_loop()
        stream = self._worker.run_step(task, step, profile, context=context)
        watch = StepWatch(self._loop_limit)
        flags = {"hitl": False, "stop": False}
        activity = asyncio.Event()
        stall_box: list[str] = []
        stall_task = asyncio.create_task(
            self._watch_stall(step, stream, flags, activity, stall_box)
        )
        try:
            async with asyncio.timeout_at(loop.time() + step.timeout_seconds) as deadline:
                async for event in stream:
                    activity.set()
                    looped = watch.observe(event)
                    if looped:
                        error = looped
                        break
                    if event.event_type == HITL_WAITING_EVENT:
                        # A human deciding is not the step running: stop the clock
                        # until the decision arrives, then re-arm it. Silence
                        # during that wait is not a stall.
                        flags["hitl"] = True
                        deadline.reschedule(None)
                        continue
                    if event.event_type == HITL_RESOLVED_EVENT:
                        flags["hitl"] = False
                        deadline.reschedule(loop.time() + step.timeout_seconds)
                        continue
                    await self._bus.publish(event)
                    self._note_usage(task.id, event)
                    if event.event_type == "worker.error":
                        error = str(event.payload.get("message", json.dumps(event.payload)))
                    payload = event.payload or {}
                    if event.event_type in ("step.result", "worker.message"):
                        text = payload.get("summary") or payload.get("text")
                        if text:
                            summaries.append(str(text))
                    await self._capture_artifacts(task, step, payload)
        except TimeoutError:
            error = stall_box[0] if stall_box else f"step timed out after {step.timeout_seconds}s"
            if not stall_box:
                await self._publish(task.id, "step.timeout", {"error": error}, step_id=step.id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced as step.failed event
            error = f"{type(exc).__name__}: {exc}"
        finally:
            flags["stop"] = True
            activity.set()
            stall_task.cancel()
            with suppress(asyncio.CancelledError):
                await stall_task
            # Close the stream explicitly: that is what tells the worker to stop
            # the sandboxed agent, which a timeout alone does not do.
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                with suppress(Exception):
                    await aclose()
        if error is None and stall_box:
            error = stall_box[0]

        if await self._state.is_cancelled(task.id):
            # Whatever the worker managed to emit, the step did not finish on its
            # own terms; it must not be recorded as completed or retried.
            step.status = StepStatus.SKIPPED
            step.error = None
            await self._publish(
                task.id, "step.cancelled", {"title": step.title}, step_id=step.id
            )
            return

        if error is not None:
            step.status = StepStatus.FAILED
            step.error = error
            await self._publish(task.id, "step.failed", {"error": error}, step_id=step.id)
            return

        step.result_summary = "\n".join(summaries)[-4000:]
        if self._verifier is not None:
            artifacts = [
                a for a in await self._state.list_artifacts(task.id) if a.step_id == step.id
            ]
            clear_verification_failure()
            if not await self._verifier.verify_step(task, step, artifacts):
                payload = _verification_payload("verification failed")
                step.status = StepStatus.FAILED
                # step.error is persisted on the plan and becomes the task-level
                # error when the plan stalls, so the reason survives both paths.
                step.error = str(payload["error"])
                await self._publish(task.id, "step.failed", payload, step_id=step.id)
                return

        step.status = StepStatus.COMPLETED
        await self._publish(
            task.id, "step.completed", {"title": step.title}, step_id=step.id
        )

    async def _watch_stall(
        self,
        step: Step,
        stream: Any,
        flags: dict[str, bool],
        activity: asyncio.Event,
        stall_box: list[str],
    ) -> None:
        """Close a silent worker stream once the stall budget is spent."""
        if step.stall_timeout_seconds <= 0:
            return
        while not flags["stop"]:
            activity.clear()
            try:
                await asyncio.wait_for(activity.wait(), step.stall_timeout_seconds)
            except TimeoutError:
                if flags["hitl"] or flags["stop"] or stall_box:
                    continue
                stall_box.append(stall_reason(step.stall_timeout_seconds))
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    with suppress(Exception):
                        await aclose()
                return

    def _note_usage(self, task_id: str, event: Event) -> None:
        if event.event_type != "worker.usage":
            return
        bucket = self._usage.setdefault(task_id, {})
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            value = event.payload.get(key)
            if isinstance(value, int):
                bucket[key] = bucket.get(key, 0) + value

    async def _capture_artifacts(self, task: Task, step: Step, payload: dict[str, Any]) -> None:
        """Persist artifacts declared in worker event payloads."""
        for spec in payload.get("artifacts") or []:
            if not isinstance(spec, dict) or not spec.get("path"):
                continue
            path = str(spec["path"])
            artifact = Artifact(
                task_id=task.id,
                step_id=step.id,
                name=str(spec.get("name") or Path(path).name),
                path=path,
                mime_type=str(spec.get("mime_type") or "application/octet-stream"),
                summary=str(spec.get("summary") or ""),
            )
            await self._state.save_artifact(artifact)
            await self._publish(
                task.id, "artifact.created",
                {"artifact_id": artifact.id, "name": artifact.name, "path": artifact.path},
                step_id=step.id,
            )

    async def _build_context(self, task: Task, plan: PlanGraph, step: Step) -> str:
        """Inject upstream result summaries and artifact lists into the prompt."""
        by_id = {s.id: s for s in plan.steps}
        artifacts = await self._state.list_artifacts(task.id)
        parts: list[str] = []
        if step.revision_notes:
            parts.append(f"Reviewer notes:\n{_clip(step.revision_notes)}")
        for dep_id in step.depends_on:
            dep = by_id.get(dep_id)
            if dep is None:
                continue
            parts.append(f"[{dep.title}] summary: {_clip(dep.result_summary) or '(none)'}")
            dep_artifacts = [a for a in artifacts if a.step_id == dep_id]
            if dep_artifacts:
                listing = ", ".join(
                    f"{a.name} ({a.path}) {_clip(a.summary)}"
                    if a.summary
                    else f"{a.name} ({a.path})"
                    for a in dep_artifacts
                )
                parts.append(f"[{dep.title}] artifacts: {listing}")
        return "\n".join(parts)

    async def _finish(
        self, task: Task, plan: PlanGraph, status: TaskStatus, event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> TaskStatus:
        if status == TaskStatus.CANCELLED:
            for step in plan.steps:
                if step.status in (StepStatus.PENDING, StepStatus.RUNNING, StepStatus.READY):
                    step.status = StepStatus.SKIPPED
        task.status = status
        await self._state.save_plan(plan)
        await self._state.save_task(task)
        await publish_task_brief(
            self._state, self._bus, task, plan, usage=self._usage.get(task.id)
        )
        await self._publish(task.id, event_type, payload or {})
        # Every terminal path funnels through here, so this is the one place
        # the task's container can be given back to the host.
        if self._sandbox is not None:
            await self._sandbox.destroy_for_task(self._state, task)
        return status

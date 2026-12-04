"""FastAPI gateway exposing REST + SSE endpoints for the LobeUI frontend."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from spoon_agent import __version__
from spoon_agent.config.profiles import configure_sandbox
from spoon_agent.config.settings import Settings, build_bus, build_state, maybe_trace
from spoon_agent.gateway.triggers import InboundEvent, TriggerFilter
from spoon_agent.models.domain import BRIEF_MIME_TYPE, Artifact, Event, Task, TaskStatus
from spoon_agent.orchestrator.base import Planner, Verifier
from spoon_agent.orchestrator.dag_scheduler import DAGScheduler
from spoon_agent.orchestrator.hitl import VALID_ACTIONS, HitlCoordinator
from spoon_agent.orchestrator.linear import TERMINAL_EVENT_TYPES, LinearTaskRunner
from spoon_agent.orchestrator.verifier import (
    ArtifactNotFound,
    ArtifactOutsideWorkspace,
    resolve_artifact_path,
)
from spoon_agent.state.base import EventBus, StateStore
from spoon_agent.worker.harness_adapter import HarnessWorkerAdapter
from spoon_agent.worker.runner import WorkerRunner
from spoon_agent.worker.sandbox import SandboxReclaimer

DEFAULT_DB_PATH = "~/.spoon-agent/spoon_agent.db"
TERMINAL_TASK_STATUSES = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)


class TaskCreate(BaseModel):
    """Request body for creating a new task."""

    goal: str = Field(min_length=1)
    scenario: str = "general"
    metadata: dict[str, Any] = Field(default_factory=dict)
    ticket_key: str | None = None


class FollowupBody(BaseModel):
    """A later question on an existing task or ticket."""

    goal: str = Field(min_length=1)


class TriggerBody(BaseModel):
    """External event that may become a task after the rule filter."""

    event_type: str
    goal: str = Field(min_length=1)
    scenario: str = "general"
    ticket_key: str | None = None
    authorized: bool = True
    dedupe_key: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class HitlDecision(BaseModel):
    """User resolution of a pending HITL request."""

    request_id: str
    action: str
    edited_args: dict[str, Any] | None = None


def create_app(
    state: StateStore | None = None,
    bus: EventBus | None = None,
    worker: WorkerRunner | None = None,
    coordinator: HitlCoordinator | None = None,
    planner: Planner | None = None,
    verifier: Verifier | None = None,
    settings: Settings | None = None,
    db_path: str = DEFAULT_DB_PATH,
    sandbox: SandboxReclaimer | None = None,
) -> FastAPI:
    """Create the local-first spoon-agent HTTP/SSE API application.

    Dependencies can be injected for testing; defaults are built from
    `Settings.from_env()` on startup, so state/event backends switch between
    SQLite and Postgres/Redis purely via environment configuration.
    Injecting a planner enables multi-step DAG scheduling; without one the
    gateway falls back to the single-step linear runner.
    """
    cfg = settings or Settings.from_env()
    if db_path != DEFAULT_DB_PATH:
        cfg = cfg.model_copy(update={"db_path": db_path})
    configure_sandbox(image=cfg.sandbox_image, bootstrap_tools=cfg.sandbox_bootstrap_tools)
    owns_state = state is None
    owns_bus = bus is None
    runners: dict[str, asyncio.Task] = {}
    triggers = TriggerFilter()
    execution_mode = "dag" if planner is not None else "linear"
    # Only DAGScheduler invokes the verifier; a verifier injected without a
    # planner would never run, so it must not be reported as active.
    task_verification = planner is not None and verifier is not None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal state, bus
        if state is None:
            state = await build_state(cfg)
        if bus is None:
            bus = maybe_trace(await build_bus(cfg), cfg)
        if coordinator is None:
            app.state.coordinator = HitlCoordinator(state, bus)
        else:
            app.state.coordinator = coordinator
        if worker is None:
            app.state.worker = HarnessWorkerAdapter(
                state, endpoint=cfg.endpoint(),
                hitl_handler=app.state.coordinator.request_decision,
            )
        else:
            app.state.worker = worker
        app.state.state = state
        app.state.bus = bus
        app.state.runners = runners
        app.state.triggers = triggers
        # Only containers this gateway created are its to remove: an injected
        # worker (tests, or a backend that is not docker) owns its lifecycle.
        reclaimer = sandbox
        if reclaimer is None and worker is None:
            reclaimer = SandboxReclaimer()
        app.state.sandbox = reclaimer
        if planner is not None:
            app.state.runner = DAGScheduler(
                state, bus, app.state.worker,
                planner=planner, verifier=verifier,
                max_concurrency=cfg.max_concurrency,
                sandbox=reclaimer,
            )
        else:
            app.state.runner = LinearTaskRunner(
                state, bus, app.state.worker, sandbox=reclaimer
            )
        yield
        # Cancel in-flight runners and let them finish before the backends close,
        # so no runner writes state to a closed store and nothing is left in
        # `running` just because the process went away.
        pending = list(runners.items())
        for _, runner_task in pending:
            runner_task.cancel()
        await asyncio.gather(*(t for _, t in pending), return_exceptions=True)
        for task_id, _ in pending:
            runners.pop(task_id, None)
            leftover = await state.get_task(task_id)
            if leftover is not None and leftover.status not in TERMINAL_TASK_STATUSES:
                leftover.status = TaskStatus.CANCELLED
                await state.save_task(leftover)
                await bus.publish(
                    _event(task_id, "task.cancelled", {"error": "gateway shutting down"})
                )
                # The cancelled runner never reached its own terminal cleanup,
                # so its container would outlive the process by days.
                if reclaimer is not None:
                    await reclaimer.destroy_for_task(state, leftover)
        # Spans of tasks that never published a terminal event would stay open,
        # and anything the SDK still buffers is dropped when the process exits.
        tracer = getattr(bus, "tracer", None)
        if tracer is not None:
            tracer.close()
        if owns_state and hasattr(state, "aclose"):
            await state.aclose()
        inner_bus = getattr(bus, "_inner", bus)
        if owns_bus and hasattr(inner_bus, "aclose"):
            await inner_bus.aclose()

    app = FastAPI(
        title="spoon-agent",
        version=__version__,
        description="SuperAgent orchestration API powered by nano-harness.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        # Wildcard CORS plus no authentication is host-reachable from any page.
        # The workbench is same-origin through the Vite proxy; other origins
        # must be listed in SPOON_CORS_ORIGINS. "*" is dropped.
        allow_origins=list(cfg.cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        """Report the effective execution capabilities of this process.

        Clients must read `execution_mode` / `task_verification` before
        treating a terminal task status as evidence that work was verified.
        """
        return {
            "status": "ok",
            "version": __version__,
            "execution_mode": execution_mode,
            "task_verification": task_verification,
        }

    async def _fail_on_crash(task_id: str, exc: BaseException) -> None:
        """Report a crashed runner, unless the task already reached a terminal
        status: a second `task.failed` would show up as a duplicate failure."""
        crashed = await state.get_task(task_id)
        if crashed is None or crashed.status in TERMINAL_TASK_STATUSES:
            return
        crashed.status = TaskStatus.FAILED
        await state.save_task(crashed)
        await bus.publish(
            _event(task_id, "task.failed", {"error": f"{type(exc).__name__}: {exc}"})
        )

    def _on_runner_done(runner_task: asyncio.Task, task_id: str) -> None:
        # Cancelled runners must be dropped too, or the dict grows per task.
        runners.pop(task_id, None)
        if runner_task.cancelled():
            return
        exc = runner_task.exception()
        if exc is not None:
            asyncio.get_running_loop().create_task(_fail_on_crash(task_id, exc))

    def _launch(task: Task) -> None:
        runner_task = asyncio.create_task(app.state.runner.run(task))
        runner_task.add_done_callback(lambda done, task_id=task.id: _on_runner_done(done, task_id))
        runners[task.id] = runner_task

    async def _reject_active_ticket(ticket_key: str | None) -> None:
        if not ticket_key:
            return
        active = await state.get_active_task_by_ticket(ticket_key)
        if active is not None:
            raise HTTPException(
                status_code=409,
                detail=f"ticket {ticket_key} already has active task {active.id}",
            )

    @app.post("/api/tasks", status_code=201)
    async def create_task(body: TaskCreate) -> dict[str, Any]:
        await _reject_active_ticket(body.ticket_key)
        task = Task(
            goal=body.goal,
            scenario=body.scenario,
            metadata=body.metadata,
            ticket_key=body.ticket_key,
        )
        await state.save_task(task)
        await bus.publish(
            _event(task.id, "task.created", {"goal": task.goal, "scenario": task.scenario})
        )
        _launch(task)
        return json.loads(task.model_dump_json())

    @app.post("/api/triggers")
    async def ingest_trigger(body: TriggerBody) -> dict[str, Any]:
        decision = triggers.evaluate(
            InboundEvent(
                event_type=body.event_type,
                payload=body.payload,
                authorized=body.authorized,
                dedupe_key=body.dedupe_key,
            )
        )
        if not decision.accept:
            return {"accepted": False, "reason": decision.reason}
        await _reject_active_ticket(body.ticket_key)
        task = Task(
            goal=body.goal,
            scenario=body.scenario,
            metadata=body.metadata,
            ticket_key=body.ticket_key,
        )
        await state.save_task(task)
        await bus.publish(
            _event(task.id, "task.created", {"goal": task.goal, "scenario": task.scenario})
        )
        _launch(task)
        return {
            "accepted": True,
            "reason": decision.reason,
            "task": json.loads(task.model_dump_json()),
        }

    @app.post("/api/tasks/{task_id}/followup", status_code=201)
    async def followup_task(task_id: str, body: FollowupBody) -> dict[str, Any]:
        parent = await state.get_task(task_id)
        if parent is None:
            raise HTTPException(status_code=404, detail="task not found")
        return await _start_followup(parent, body.goal)

    @app.post("/api/tasks/by-ticket/{ticket_key}/followup", status_code=201)
    async def followup_ticket(ticket_key: str, body: FollowupBody) -> dict[str, Any]:
        parent = await state.get_active_task_by_ticket(ticket_key)
        if parent is not None:
            raise HTTPException(
                status_code=409,
                detail=f"ticket {ticket_key} already has active task {parent.id}",
            )
        parent = await state.get_latest_task_by_ticket(ticket_key)
        if parent is None:
            raise HTTPException(status_code=404, detail="no task for that ticket")
        return await _start_followup(parent, body.goal)

    async def _start_followup(parent: Task, goal: str) -> dict[str, Any]:
        if parent.status not in TERMINAL_TASK_STATUSES:
            raise HTTPException(status_code=409, detail="task is still active")
        artifacts = await state.list_artifacts(parent.id)
        kept = [item for item in artifacts if item.mime_type != BRIEF_MIME_TYPE]
        listing = ", ".join(f"{item.name} ({item.path})" for item in kept) or "(none)"
        child = Task(
            goal=f"Follow-up: {goal}\nParent goal: {parent.goal}\nExisting artifacts: {listing}",
            scenario=parent.scenario,
            workspace_dir=parent.workspace_dir,
            ticket_key=parent.ticket_key,
            parent_task_id=parent.id,
            metadata=dict(parent.metadata),
        )
        await state.save_task(child)
        for item in kept:
            await state.save_artifact(
                Artifact(
                    task_id=child.id,
                    name=item.name,
                    path=item.path,
                    mime_type=item.mime_type,
                    summary=item.summary,
                )
            )
        await bus.publish(
            _event(
                child.id,
                "task.followup",
                {"parent_task_id": parent.id, "ticket_key": child.ticket_key, "goal": goal},
            )
        )
        _launch(child)
        return json.loads(child.model_dump_json())

    @app.get("/api/briefs")
    async def list_briefs(
        since: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        return await state.list_briefs(since=since, status=status)

    @app.get("/api/tasks")
    async def list_tasks() -> list[dict[str, Any]]:
        tasks = await state.list_tasks()
        return [json.loads(t.model_dump_json()) for t in tasks]

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        task = await state.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        plan = await state.get_plan(task_id)
        result = json.loads(task.model_dump_json())
        result["plan"] = json.loads(plan.model_dump_json()) if plan else None
        return result

    @app.post("/api/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str) -> dict[str, str]:
        task = await state.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        await state.request_cancel(task_id)
        await bus.publish(_event(task_id, "task.cancel_requested", {}))
        return {"status": "cancel_requested"}

    @app.post("/api/tasks/{task_id}/hitl")
    async def submit_hitl_decision(task_id: str, body: HitlDecision) -> dict[str, str]:
        if await state.get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")
        if body.action not in VALID_ACTIONS:
            raise HTTPException(
                status_code=422, detail=f"action must be one of {sorted(VALID_ACTIONS)}"
            )
        decision: dict[str, Any] = {"action": body.action}
        if body.edited_args is not None:
            decision["edited_args"] = body.edited_args
        # Ownership is checked here: a request id alone must not be resolvable
        # through an unrelated task's endpoint.
        if not await app.state.coordinator.resolve(task_id, body.request_id, decision):
            raise HTTPException(
                status_code=404, detail="no pending HITL request with that id for this task"
            )
        return {"status": "resolved"}

    @app.get("/api/tasks/{task_id}/artifacts")
    async def list_artifacts(task_id: str) -> list[dict[str, Any]]:
        if await state.get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")
        artifacts = await state.list_artifacts(task_id)
        return [json.loads(a.model_dump_json()) for a in artifacts]

    @app.get("/api/tasks/{task_id}/artifacts/{artifact_id}/content")
    async def artifact_content(task_id: str, artifact_id: str):
        artifact = await state.get_artifact(artifact_id)
        if artifact is None or artifact.task_id != task_id:
            raise HTTPException(status_code=404, detail="artifact not found")
        task = await state.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        try:
            path = resolve_artifact_path(artifact, task)
        except ArtifactOutsideWorkspace as exc:
            raise HTTPException(
                status_code=403, detail="artifact path escapes task workspace"
            ) from exc
        except ArtifactNotFound as exc:
            raise HTTPException(status_code=404, detail="artifact file missing on disk") from exc
        return FileResponse(path, media_type=artifact.mime_type, filename=artifact.name)

    @app.get("/api/tasks/{task_id}/events")
    async def task_events(task_id: str, request: Request, after_seq: int = 0) -> StreamingResponse:
        if await state.get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")
        last_event_id = request.headers.get("last-event-id")
        if last_event_id and last_event_id.isdigit():
            after_seq = max(after_seq, int(last_event_id))

        async def stream() -> AsyncIterator[str]:
            async for event in bus.subscribe(task_id, after_seq):
                payload = json.loads(event.model_dump_json())
                yield f"id: {event.seq}\nevent: {event.event_type}\ndata: {json.dumps(payload)}\n\n"
                if event.event_type in TERMINAL_EVENT_TYPES:
                    return
                if await request.is_disconnected():
                    return

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def _event(task_id: str, event_type: str, payload: dict[str, Any]) -> Event:
    return Event(task_id=task_id, event_type=event_type, payload=payload)

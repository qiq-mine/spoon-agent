"""FastAPI gateway exposing REST + SSE endpoints for the LobeUI frontend."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from spoon_agent import __version__
from spoon_agent.models.domain import Event, Task
from spoon_agent.orchestrator.linear import TERMINAL_EVENT_TYPES, LinearTaskRunner
from spoon_agent.state.base import EventBus, StateStore
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore
from spoon_agent.worker.harness_adapter import HarnessWorkerAdapter
from spoon_agent.worker.runner import WorkerRunner

DEFAULT_DB_PATH = "~/.spoon-agent/spoon_agent.db"


class TaskCreate(BaseModel):
    """Request body for creating a new task."""

    goal: str = Field(min_length=1)
    scenario: str = "general"
    metadata: dict[str, Any] = Field(default_factory=dict)


def create_app(
    state: StateStore | None = None,
    bus: EventBus | None = None,
    worker: WorkerRunner | None = None,
    db_path: str = DEFAULT_DB_PATH,
) -> FastAPI:
    """Create the local-first spoon-agent HTTP/SSE API application.

    Dependencies can be injected for testing; defaults are built lazily on
    startup (SQLite under ~/.spoon-agent, HarnessWorkerAdapter worker).
    """
    owns_state = state is None
    owns_bus = bus is None
    runners: dict[str, asyncio.Task] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal state, bus
        if state is None:
            sqlite_state = SqliteStateStore(db_path)
            await sqlite_state.init()
            state = sqlite_state
        if bus is None:
            sqlite_bus = SqliteEventBus(db_path)
            await sqlite_bus.init()
            bus = sqlite_bus
        if worker is None:
            app.state.worker = HarnessWorkerAdapter(state)
        else:
            app.state.worker = worker
        app.state.runner = LinearTaskRunner(state, bus, app.state.worker)
        app.state.state = state
        app.state.bus = bus
        yield
        for task in runners.values():
            task.cancel()
        if owns_state and isinstance(state, SqliteStateStore):
            await state.aclose()
        if owns_bus and isinstance(bus, SqliteEventBus):
            await bus.aclose()

    app = FastAPI(
        title="spoon-agent",
        version=__version__,
        description="SuperAgent orchestration API powered by nano-harness.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/api/tasks", status_code=201)
    async def create_task(body: TaskCreate) -> dict[str, Any]:
        task = Task(goal=body.goal, scenario=body.scenario, metadata=body.metadata)
        await state.save_task(task)
        await bus.publish(
            _event(task.id, "task.created", {"goal": task.goal, "scenario": task.scenario})
        )
        runners[task.id] = asyncio.create_task(app.state.runner.run(task))
        return json.loads(task.model_dump_json())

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

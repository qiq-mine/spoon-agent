"""Integration test: gateway with injected planner runs a multi-step DAG."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from spoon_agent.gateway.app import create_app
from spoon_agent.models.domain import PlanGraph, Step, Task
from spoon_agent.state.sqlite import SqliteEventBus, SqliteStateStore

from .test_task_flow import FakeWorker, parse_sse, wait_for_status


class StubPlanner:
    """Deterministic diamond-shaped planner for integration coverage."""

    async def plan(self, task: Task) -> PlanGraph:
        return PlanGraph(
            task_id=task.id,
            steps=[
                Step(id="s1", title="root", goal="g", worker_role="researcher"),
                Step(id="s2", title="left", goal="g", worker_role="coder", depends_on=["s1"]),
                Step(id="s3", title="right", goal="g", worker_role="coder", depends_on=["s1"]),
                Step(
                    id="s4", title="join", goal="g", worker_role="writer",
                    depends_on=["s2", "s3"],
                ),
            ],
        )

    async def replan(self, task, current, failed_step) -> PlanGraph:  # pragma: no cover
        raise NotImplementedError


@pytest.fixture
async def deps(tmp_path: Path):
    state = SqliteStateStore(db_path=tmp_path / "db.sqlite", workspace_root=tmp_path / "ws")
    bus = SqliteEventBus(db_path=tmp_path / "db.sqlite")
    await state.init()
    await bus.init()
    yield state, bus
    await state.aclose()
    await bus.aclose()


class StubVerifier:
    """Verifier double; capability reporting only checks whether one is wired."""

    async def verify_step(self, task, step, artifacts) -> bool:
        return True

    async def verify_task(self, task, plan, artifacts) -> bool:
        return True


async def probe_health(**kwargs) -> dict:
    app = create_app(**kwargs)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return (await client.get("/health")).json()


async def test_health_reports_linear_by_default() -> None:
    caps = await probe_health()
    assert caps["execution_mode"] == "linear"
    assert caps["task_verification"] is False


async def test_health_does_not_claim_verification_without_a_planner() -> None:
    # The linear runner never invokes a verifier, so injecting one alone must
    # not make the gateway advertise task-level verification.
    caps = await probe_health(verifier=StubVerifier())
    assert caps["execution_mode"] == "linear"
    assert caps["task_verification"] is False


async def test_health_reports_dag_and_verification_when_both_injected() -> None:
    caps = await probe_health(planner=StubPlanner(), verifier=StubVerifier())
    assert caps["execution_mode"] == "dag"
    assert caps["task_verification"] is True


async def test_gateway_runs_dag_plan(deps) -> None:
    state, bus = deps
    app = create_app(state=state, bus=bus, worker=FakeWorker(count=2), planner=StubPlanner())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            task_id = (await client.post("/api/tasks", json={"goal": "dag job"})).json()["id"]
            final = await wait_for_status(client, task_id, {"completed", "failed"})
            assert final["status"] == "completed"

            steps = {s["id"]: s for s in final["plan"]["steps"]}
            assert set(steps) == {"s1", "s2", "s3", "s4"}
            assert all(s["status"] == "completed" for s in steps.values())

            sse = parse_sse((await client.get(f"/api/tasks/{task_id}/events")).text)
            types = [e["event"] for e in sse]
            started = [e["data"]["step_id"] for e in sse if e["event"] == "step.started"]
            assert started[0] == "s1"
            assert started[-1] == "s4"
            assert set(started[1:3]) == {"s2", "s3"}
            assert types.count("step.completed") == 4
            assert types[-1] == "task.completed"

"""LLM-backed Planner producing validated PlanGraphs with replan support."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

from spoon_agent.models.domain import DEFAULT_MAX_REPLANS, PlanGraph, Step, StepStatus, Task
from spoon_agent.orchestrator.topologies import compile_topology


class LLMClient(Protocol):
    """Minimal LLM contract: prompt in, raw text out."""

    async def complete(self, prompt: str) -> str: ...


class PlannerStep(BaseModel):
    """Schema for a single step in the planner's JSON output."""

    id: str
    title: str
    goal: str
    worker_role: str = "coder"
    depends_on: list[str] = Field(default_factory=list)
    timeout_seconds: int = 600
    max_retries: int = 1
    review_role: str | None = None
    max_review_rounds: int = 2


class PlannerOutput(BaseModel):
    """JSON Schema the planner response is validated against."""

    steps: list[PlannerStep] = Field(min_length=1)


PLAN_PROMPT = """\
You are the planner of spoon-agent, a multi-agent SuperAgent platform.
Decompose the user's goal into a DAG of steps executed by specialized workers.

Available worker roles:
- researcher: web research and evidence gathering
- writer: report synthesis and artifact writing
- coder: repository analysis, implementation, running builds/tests
- verifier: independent test/lint verification
- critic: read-only review of another step's deliverable
- synthesizer: combine parallel analyses into one conclusion

Task goal: {goal}
Scenario: {scenario}

Respond with ONLY a JSON object:
{{"steps": [{{"id": "s1", "title": "...", "goal": "...", "worker_role": "...",
"depends_on": [], "timeout_seconds": 600, "max_retries": 1}}]}}
Rules: unique short ids, depends_on references earlier ids only, keep it minimal.
"""

REPLAN_PROMPT = """\
A step of the current plan failed. Produce replacement steps that recover the task.

Task goal: {goal}
Failed step: {failed_title} ({failed_id}): {failed_goal}
Error: {error}

Completed steps (keep, you may depend on their ids):
{completed}

Remaining steps that were dropped:
{dropped}

Respond with ONLY a JSON object:
{{"steps": [{{"id": "...", "title": "...", "goal": "...", "worker_role": "...",
"depends_on": [...], "timeout_seconds": 600, "max_retries": 1}}]}}
New step ids must not collide with completed ids.
"""


class PlanningError(RuntimeError):
    """Raised when the LLM output cannot be turned into a valid PlanGraph."""


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise PlanningError(f"no JSON object in planner response: {text[:200]}")
    return json.loads(text[start : end + 1])


class LLMPlanner:
    """Planner implementation validating LLM output into an acyclic PlanGraph."""

    def __init__(
        self,
        llm: LLMClient | Callable[[str], Awaitable[str]],
        max_replans: int = DEFAULT_MAX_REPLANS,
    ):
        self._complete = llm.complete if hasattr(llm, "complete") else llm
        self._max_replans = max_replans

    @property
    def max_replans(self) -> int:
        return self._max_replans

    async def plan(self, task: Task) -> PlanGraph:
        compiled = compile_topology(task)
        if compiled is not None:
            self._check_graph(compiled)
            return compiled
        prompt = PLAN_PROMPT.format(goal=task.goal, scenario=task.scenario)
        raw = await self._complete(prompt)
        output = self._validate(raw)
        plan = PlanGraph(
            task_id=task.id,
            steps=[Step(**s.model_dump()) for s in output.steps],
        )
        self._check_graph(plan)
        return plan

    async def replan(self, task: Task, current: PlanGraph, failed_step: Step) -> PlanGraph:
        # The budget is read from the plan, not from this instance: one planner
        # serves every task in the gateway, so an instance counter would let the
        # first tasks starve all later ones.
        if current.replans_used >= self._max_replans:
            raise PlanningError(
                f"replan budget exhausted ({current.replans_used}/{self._max_replans})"
            )

        completed = [s for s in current.steps if s.status == StepStatus.COMPLETED]
        completed_ids = {s.id for s in completed}
        dropped = [
            s
            for s in current.steps
            if s.id != failed_step.id
            and s.status == StepStatus.PENDING
            and s.id not in completed_ids
        ]
        prompt = REPLAN_PROMPT.format(
            goal=task.goal,
            failed_title=failed_step.title,
            failed_id=failed_step.id,
            failed_goal=failed_step.goal,
            error=failed_step.error or "unknown",
            completed="\n".join(
                f"- {s.id}: {s.title} -> {s.result_summary or 'ok'}" for s in completed
            )
            or "(none)",
            dropped="\n".join(f"- {s.id}: {s.title}" for s in dropped) or "(none)",
        )
        raw = await self._complete(prompt)
        output = self._validate(raw)

        new_steps = [Step(**s.model_dump()) for s in output.steps]
        if any(s.id in completed_ids for s in new_steps):
            raise PlanningError("replan steps collide with completed step ids")
        merged = PlanGraph(
            task_id=task.id,
            version=current.version + 1,
            steps=[*completed, *new_steps],
            # Counted only once the merged graph validates: raising above must
            # not consume the task's budget.
            replans_used=current.replans_used + 1,
        )
        self._check_graph(merged)
        return merged

    def _validate(self, raw: str) -> PlannerOutput:
        try:
            data = _extract_json(raw)
            return PlannerOutput.model_validate(data)
        except (ValidationError, json.JSONDecodeError) as exc:
            raise PlanningError(f"invalid planner output: {exc}") from exc

    def _check_graph(self, plan: PlanGraph) -> None:
        ids = {s.id for s in plan.steps}
        if len(ids) != len(plan.steps):
            raise PlanningError("duplicate step ids")
        for step in plan.steps:
            for dep in step.depends_on:
                if dep not in ids:
                    raise PlanningError(f"step {step.id} depends on unknown step {dep}")
        if plan.has_cycles():
            raise PlanningError("plan graph contains a cycle")

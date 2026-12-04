"""Compile high-level collaboration patterns into an ordinary PlanGraph.

The scheduler stays the only executor. `iterative` is a writer plus a critic,
and a failed review rewinds that pair locally (see `apply_review_rounds`).
`debate` is a fan-out of independent analyses joined by one synthesizer.
Downstream prompts receive artifact paths and short summaries, which the
scheduler already builds; these templates do not inline file bodies.
"""

from __future__ import annotations

from spoon_agent.models.domain import PlanGraph, Step, StepStatus, Task


def expand_iterative(
    author: Step, *, review_role: str = "critic", max_review_rounds: int = 2
) -> list[Step]:
    """Author step plus a dependent reviewer. Failures rewind this pair only."""
    drafted = author.model_copy(
        update={"review_role": review_role, "max_review_rounds": max_review_rounds}
    )
    reviewer = Step(
        id=f"{author.id}__review",
        title=f"Review {author.title}",
        goal=(
            f"Review the deliverable of step {author.id}. "
            "If it is not acceptable, fail the step and say what must change."
        ),
        worker_role=review_role,
        depends_on=[author.id],
    )
    return [drafted, reviewer]


def expand_debate(
    topic: str,
    perspectives: list[str],
    *,
    synthesizer_role: str = "synthesizer",
) -> list[Step]:
    """One independent step per perspective, then a single synthesizer."""
    if len(perspectives) < 2:
        raise ValueError("debate needs at least two perspectives")
    branches: list[Step] = []
    for index, name in enumerate(perspectives):
        label = str(name).strip() or f"view-{index + 1}"
        branches.append(
            Step(
                id=f"debate_{index + 1}",
                title=label,
                goal=(
                    f"Analyze this topic from the {label} perspective: {topic}. "
                    "Write the analysis to a file in the task workspace and "
                    "summarize it; do not paste the full text into your reply."
                ),
                worker_role="researcher",
            )
        )
    branches.append(
        Step(
            id="debate_synthesis",
            title="Synthesize",
            goal=(
                f"Read the perspective artifacts for: {topic}. "
                "Use their paths and summaries; write one conclusion."
            ),
            worker_role=synthesizer_role,
            depends_on=[step.id for step in branches],
        )
    )
    return branches


def compile_topology(task: Task) -> PlanGraph | None:
    """Build a plan from `task.metadata['topology']`, or None to use the LLM."""
    kind = str(task.metadata.get("topology") or "").strip().lower()
    if kind == "iterative":
        rounds = int(task.metadata.get("max_review_rounds") or 2)
        role = str(task.metadata.get("author_role") or "coder")
        steps = expand_iterative(
            Step(id="draft", title="Draft", goal=task.goal, worker_role=role),
            max_review_rounds=rounds,
        )
        return PlanGraph(task_id=task.id, steps=steps)
    if kind == "debate":
        raw = task.metadata.get("perspectives") or ["pro", "con", "risk"]
        if not isinstance(raw, (list, tuple)):
            raise ValueError("debate perspectives must be a list of strings")
        perspectives = [str(item) for item in raw]
        return PlanGraph(task_id=task.id, steps=expand_debate(task.goal, perspectives))
    return None


def apply_review_rounds(plan: PlanGraph) -> bool:
    """Rewind an author and its reviewer while local review rounds remain.

    Returns whether any step was put back to pending. A pair that has used its
    rounds is frozen (retries exhausted) so the failure stays a failure.
    """
    by_id = {step.id: step for step in plan.steps}
    changed = False
    for step in plan.steps:
        if step.status != StepStatus.FAILED:
            continue
        author = _author_for(step, by_id)
        if author is None:
            continue
        if author.review_round >= author.max_review_rounds:
            _freeze(author)
            if step is not author:
                _freeze(step)
            continue
        note = (step.error or step.result_summary or "review rejected the deliverable").strip()
        author.review_round += 1
        author.revision_notes = f"{author.revision_notes}\n{note}".strip()
        _rewind(author)
        if step is not author:
            _rewind(step)
        changed = True
    return changed


def _author_for(failed: Step, by_id: dict[str, Step]) -> Step | None:
    if failed.review_role:
        return failed
    for dep_id in failed.depends_on:
        upstream = by_id.get(dep_id)
        if upstream is not None and upstream.review_role == failed.worker_role:
            return upstream
    return None


def _rewind(step: Step) -> None:
    step.status = StepStatus.PENDING
    step.error = None
    step.result_summary = ""


def _freeze(step: Step) -> None:
    step.retry_count = max(step.retry_count, step.max_retries)

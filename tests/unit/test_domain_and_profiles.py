"""Unit tests for spoon-agent domain models and default worker profiles."""

from spoon_agent import DEFAULT_PROFILES, PlanGraph, SandboxType, Step, StepStatus


def test_default_profiles_use_docker_sandbox() -> None:
    for role in ("researcher", "writer", "coder", "verifier"):
        assert role in DEFAULT_PROFILES
        assert DEFAULT_PROFILES[role].sandbox == SandboxType.DOCKER


def test_plan_graph_ready_steps_and_cycle_detection() -> None:
    s1 = Step(id="s1", title="Research", goal="Gather sources", worker_role="researcher")
    s2 = Step(id="s2", title="Write", goal="Draft report", worker_role="writer", depends_on=["s1"])
    plan = PlanGraph(task_id="task_1", steps=[s1, s2])

    assert not plan.has_cycles()
    assert [s.id for s in plan.ready_steps()] == ["s1"]

    s1.status = StepStatus.COMPLETED
    assert [s.id for s in plan.ready_steps()] == ["s2"]


def test_plan_graph_detects_cycle() -> None:
    s1 = Step(id="s1", title="A", goal="A", depends_on=["s2"])
    s2 = Step(id="s2", title="B", goal="B", depends_on=["s1"])
    plan = PlanGraph(task_id="task_cycle", steps=[s1, s2])

    assert plan.has_cycles()

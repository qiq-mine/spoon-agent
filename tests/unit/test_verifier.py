"""Unit tests for scenario verifiers."""

from __future__ import annotations

from pathlib import Path

from spoon_agent.models.domain import Artifact, PlanGraph, Step
from spoon_agent.models.domain import Task
from spoon_agent.orchestrator.verifier import (
    CodeVerifier,
    CommandResult,
    ResearchVerifier,
    ScenarioVerifier,
)


class FakeRunner:
    def __init__(self, results: dict[str, int]) -> None:
        self.results = results
        self.calls: list[tuple[str, str]] = []

    async def run(self, command: str, cwd: str) -> CommandResult:
        self.calls.append((command, cwd))
        return CommandResult(exit_code=self.results.get(command, 0), output="")


async def test_code_verifier_checks_exit_codes(tmp_path: Path) -> None:
    runner = FakeRunner({"pytest -q": 0, "ruff check .": 0})
    verifier = CodeVerifier(runner=runner)
    task = Task(goal="g", scenario="code", workspace_dir=str(tmp_path))
    plan = PlanGraph(task_id=task.id)

    assert await verifier.verify_task(task, plan, [])
    assert runner.calls == [("pytest -q", str(tmp_path)), ("ruff check .", str(tmp_path))]

    failing = CodeVerifier(runner=FakeRunner({"pytest -q": 1}))
    assert not await failing.verify_task(task, plan, [])


async def test_code_verifier_custom_commands(tmp_path: Path) -> None:
    runner = FakeRunner({"make test": 0})
    verifier = CodeVerifier(runner=runner)
    task = Task(
        goal="g", scenario="code", workspace_dir=str(tmp_path),
        metadata={"verify_commands": ["make test"]},
    )
    assert await verifier.verify_task(task, PlanGraph(task_id=task.id), [])
    assert runner.calls == [("make test", str(tmp_path))]


async def test_code_verifier_step_gates_only_verifier_role(tmp_path: Path) -> None:
    runner = FakeRunner({"pytest -q": 1})
    verifier = CodeVerifier(runner=runner)
    task = Task(goal="g", scenario="code", workspace_dir=str(tmp_path))
    coder_step = Step(title="impl", goal="g", worker_role="coder")
    verifier_step = Step(title="check", goal="g", worker_role="verifier")

    assert await verifier.verify_step(task, coder_step, [])
    assert not await verifier.verify_step(task, verifier_step, [])


async def test_research_verifier_full_check(tmp_path: Path) -> None:
    report = tmp_path / "report.md"
    report.write_text(
        "# 调研报告\n\n正文内容 [1]\n\n## 结论\n结论内容\n\n## 参考\n[1] https://example.com/src\n",
        encoding="utf-8",
    )
    artifact = Artifact(
        task_id="t", name="report.md", path=str(report), mime_type="text/markdown"
    )
    verifier = ResearchVerifier()
    task = Task(goal="g", scenario="research")

    assert await verifier.verify_task(task, PlanGraph(task_id="t"), [artifact])


async def test_research_verifier_rejects_bad_reports(tmp_path: Path) -> None:
    verifier = ResearchVerifier()
    task = Task(goal="g", scenario="research")

    missing = Artifact(task_id="t", name="report.md", path=str(tmp_path / "nope.md"))
    assert not await verifier.verify_task(task, PlanGraph(task_id="t"), [missing])

    no_citations = tmp_path / "report.md"
    no_citations.write_text("## 结论\nok\n## 参考\n无", encoding="utf-8")
    art = Artifact(task_id="t", name="report.md", path=str(no_citations))
    assert not await verifier.verify_task(task, PlanGraph(task_id="t"), [art])

    missing_section = tmp_path / "report2.md"
    missing_section.write_text("## 结论\n见 https://example.com", encoding="utf-8")
    art2 = Artifact(task_id="t", name="report2.md", path=str(missing_section))
    assert not await verifier.verify_task(task, PlanGraph(task_id="t"), [art2])


async def test_scenario_verifier_dispatch(tmp_path: Path) -> None:
    code_runner = FakeRunner({"pytest -q": 0, "ruff check .": 0})
    verifier = ScenarioVerifier(code=CodeVerifier(runner=code_runner))

    code_task = Task(goal="g", scenario="code_engineering", workspace_dir=str(tmp_path))
    assert await verifier.verify_task(code_task, PlanGraph(task_id="x"), [])
    assert code_runner.calls

    report = tmp_path / "report.md"
    report.write_text("## 结论\nc\n## 参考\nhttps://e.com", encoding="utf-8")
    research_task = Task(goal="g", scenario="deep_research")
    art = Artifact(task_id="y", name="report.md", path=str(report))
    assert await verifier.verify_task(research_task, PlanGraph(task_id="y"), [art])

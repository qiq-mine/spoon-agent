"""Missing acceptance tools stay a tool fault, including the pip bootstrap."""

from spoon_agent.models.domain import PlanGraph, Task
from spoon_agent.orchestrator.verifier import (
    CodeVerifier,
    CommandPolicy,
    CommandResult,
    last_verification_failure,
)


class ScriptedRunner:
    def __init__(self, responses: dict[str, CommandResult]) -> None:
        self.responses = responses
        self.calls: list[str] = []
        self._installed = False

    async def run(self, command: str, cwd: str) -> CommandResult:
        self.calls.append(command)
        if command.startswith("python -m pip install") and self.responses[command].exit_code == 0:
            self._installed = True
        if command.startswith("command -v ") and self._installed:
            return CommandResult(0, command.split()[-1])
        return self.responses[command]


async def test_bootstrap_installs_pytest_then_runs_it(tmp_path) -> None:
    runner = ScriptedRunner(
        {
            "command -v pytest": CommandResult(127, "bash: pytest: command not found"),
            "python -m pip install --disable-pip-version-check -q pytest": CommandResult(0, ""),
            "pytest -q": CommandResult(0, "1 passed"),
        }
    )
    verifier = CodeVerifier(runner=runner, policy=CommandPolicy(["pytest -q"]), bootstrap=True)
    task = Task(goal="g", scenario="code", workspace_dir=str(tmp_path))
    assert await verifier.verify_task(task, PlanGraph(task_id=task.id), []) is True
    assert runner.calls == [
        "command -v pytest",
        "python -m pip install --disable-pip-version-check -q pytest",
        "command -v pytest",
        "pytest -q",
    ]


async def test_bootstrap_failure_names_the_image_and_does_not_pass(tmp_path) -> None:
    runner = ScriptedRunner(
        {
            "command -v pytest": CommandResult(127, "pytest: not found"),
            "python -m pip install --disable-pip-version-check -q pytest": CommandResult(
                1, "network unreachable"
            ),
        }
    )
    verifier = CodeVerifier(runner=runner, policy=CommandPolicy(["pytest -q"]), bootstrap=True)
    task = Task(goal="g", workspace_dir=str(tmp_path))
    assert await verifier.verify_task(task, PlanGraph(task_id=task.id), []) is False
    failure = last_verification_failure()
    assert failure is not None and failure.kind == "missing_tool"
    assert "network unreachable" in failure.output
    assert "Dockerfile" in failure.reason

"""Independent verifiers that check deliverables instead of trusting agents.

- CodeVerifier: runs acceptance commands (pytest / ruff / custom) and checks
  exit codes.
- ResearchVerifier: checks the report artifact exists on disk, contains the
  required sections and carries traceable citations.
- ScenarioVerifier: dispatches by task.scenario.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path

from spoon_agent.models.domain import Artifact, PlanGraph, Step, Task

DEFAULT_CODE_COMMANDS = ["pytest -q", "ruff check ."]
DEFAULT_REQUIRED_SECTIONS = ["## 结论", "## 参考"]
CITATION_PATTERN = re.compile(r"https?://\S+|\[\d+\]")


@dataclass
class CommandResult:
    exit_code: int
    output: str


class CommandRunner:
    """Runs a shell command; production wires this into the sandbox backend."""

    async def run(self, command: str, cwd: str) -> CommandResult:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        return CommandResult(exit_code=proc.returncode or 0, output=out.decode(errors="replace"))


class CodeVerifier:
    """Verifies code-engineering tasks by executing acceptance commands."""

    def __init__(self, runner: CommandRunner | None = None) -> None:
        self._runner = runner or CommandRunner()

    def _commands(self, task: Task) -> list[str]:
        commands = task.metadata.get("verify_commands")
        return list(commands) if commands else list(DEFAULT_CODE_COMMANDS)

    async def verify_step(self, task: Task, step: Step, artifacts: list[Artifact]) -> bool:
        # Only verifier-role steps gate on command execution; coder steps are
        # verified at task level to avoid running the suite after every step.
        if step.worker_role != "verifier":
            return True
        return await self._run_commands(task)

    async def verify_task(self, task: Task, plan: PlanGraph, artifacts: list[Artifact]) -> bool:
        return await self._run_commands(task)

    async def _run_commands(self, task: Task) -> bool:
        cwd = task.workspace_dir or "."
        for command in self._commands(task):
            result = await self._runner.run(command, cwd)
            if result.exit_code != 0:
                return False
        return True


class ResearchVerifier:
    """Verifies deep-research reports: on-disk artifact, sections, citations."""

    def __init__(self, required_sections: list[str] | None = None) -> None:
        self._required_sections = (
            required_sections if required_sections is not None else DEFAULT_REQUIRED_SECTIONS
        )

    async def verify_step(self, task: Task, step: Step, artifacts: list[Artifact]) -> bool:
        if step.worker_role != "writer":
            return True
        for artifact in artifacts:
            if await self._check(artifact):
                return True
        return False

    async def verify_task(self, task: Task, plan: PlanGraph, artifacts: list[Artifact]) -> bool:
        report_names = task.metadata.get("report_names", ["report"])
        candidates = [
            a
            for a in artifacts
            if any(name in a.name.lower() for name in report_names)
            or a.mime_type in ("text/markdown", "text/plain")
        ]
        for artifact in candidates:
            if await self._check(artifact):
                return True
        return False

    async def _check(self, artifact: Artifact) -> bool:
        path = Path(artifact.path)
        if not path.is_file():
            return False
        content = path.read_text(encoding="utf-8", errors="replace")
        if not content.strip():
            return False
        if any(section not in content for section in self._required_sections):
            return False
        return bool(CITATION_PATTERN.search(content))


class ScenarioVerifier:
    """Routes verification to the strategy matching the task scenario."""

    def __init__(
        self,
        code: CodeVerifier | None = None,
        research: ResearchVerifier | None = None,
    ) -> None:
        self._code = code or CodeVerifier()
        self._research = research or ResearchVerifier()

    def _pick(self, task: Task):
        if task.scenario in ("research", "deep_research"):
            return self._research
        return self._code

    async def verify_step(self, task: Task, step: Step, artifacts: list[Artifact]) -> bool:
        return await self._pick(task).verify_step(task, step, artifacts)

    async def verify_task(self, task: Task, plan: PlanGraph, artifacts: list[Artifact]) -> bool:
        return await self._pick(task).verify_task(task, plan, artifacts)

"""Independent verifiers that check deliverables instead of trusting agents.

- CodeVerifier: runs allowlisted acceptance commands through an injected
  sandbox CommandRunner and checks exit codes. There is no host fallback: when
  no runner is wired, verification fails closed instead of executing anything.
- ResearchVerifier: checks the report artifact exists on disk, contains the
  required sections and carries traceable citations.
- ScenarioVerifier: dispatches by task.scenario.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from spoon_agent.config.profiles import DEFAULT_VERIFY_COMMANDS
from spoon_agent.models.domain import Artifact, PlanGraph, Step, Task

DEFAULT_REQUIRED_SECTIONS = ["## 结论", "## 参考"]
CITATION_PATTERN = re.compile(r"https?://\S+|\[\d+\]")

NO_RUNNER_EXIT_CODE = 127
NO_RUNNER_REASON = (
    "no sandbox command runner configured; acceptance commands are never "
    "executed on the gateway host, so this task cannot be verified"
)


class VerificationError(RuntimeError):
    """Raised when acceptance commands are not permitted by server policy."""


@dataclass
class CommandResult:
    exit_code: int
    output: str


class CommandRunner(Protocol):
    """Executes one acceptance command; implementations must run it in the sandbox."""

    async def run(self, command: str, cwd: str) -> CommandResult: ...


class UnavailableCommandRunner:
    """Default runner: reports failure rather than touching the host shell."""

    async def run(self, command: str, cwd: str) -> CommandResult:
        return CommandResult(exit_code=NO_RUNNER_EXIT_CODE, output=NO_RUNNER_REASON)


class CommandPolicy:
    """Server-side allowlist deciding which acceptance commands may run.

    Task metadata can only select commands the operator already allowed. A
    request for anything else raises instead of being silently dropped, so a
    task can never look verified by commands that never ran.
    """

    def __init__(self, allowed: Sequence[str] = DEFAULT_VERIFY_COMMANDS) -> None:
        cleaned = [str(a).strip() for a in allowed]
        self._allowed = tuple(dict.fromkeys(a for a in cleaned if a))
        self._lookup = frozenset(self._allowed)

    @property
    def allowed(self) -> tuple[str, ...]:
        return self._allowed

    def resolve(self, task: Task) -> list[str]:
        requested = task.metadata.get("verify_commands")
        if requested is None:
            commands = list(self._allowed)
        else:
            if isinstance(requested, str):
                requested = [requested]
            if not isinstance(requested, (list, tuple)):
                raise VerificationError("verify_commands must be a string or a list of strings")
            commands = [str(c).strip() for c in requested if str(c).strip()]
            denied = [c for c in commands if c not in self._lookup]
            if denied:
                raise VerificationError(
                    f"verify_commands {denied} not permitted by server policy; "
                    f"allowed: {list(self._allowed)}"
                )
        if not commands:
            raise VerificationError(
                "no acceptance commands available; refusing to pass a task without verification"
            )
        return commands


class CodeVerifier:
    """Verifies code-engineering tasks by executing allowlisted commands."""

    def __init__(
        self, runner: CommandRunner | None = None, policy: CommandPolicy | None = None
    ) -> None:
        self._runner = runner or UnavailableCommandRunner()
        self._policy = policy or CommandPolicy()

    @property
    def policy(self) -> CommandPolicy:
        return self._policy

    def _commands(self, task: Task) -> list[str]:
        return self._policy.resolve(task)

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

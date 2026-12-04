"""Independent verifiers that check deliverables instead of trusting agents.

- CodeVerifier: runs allowlisted acceptance commands through an injected
  CommandRunner and checks exit codes. SandboxCommandRunner is the real one: it
  executes inside the task's docker sandbox. There is no host fallback — when
  no runner is wired, verification fails closed instead of executing anything.
- ResearchVerifier: checks the report artifact is a regular file inside the
  task workspace, contains the required sections and carries traceable
  citations. Artifact paths are worker-declared, so the same containment rule
  the download endpoint uses applies here (`resolve_artifact_path`).
- ScenarioVerifier: dispatches by task.scenario.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
from collections.abc import Callable, Sequence
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from spoon_agent.config.profiles import (
    DEFAULT_VERIFY_COMMANDS,
    RECOMMENDED_SANDBOX_IMAGE,
    current_sandbox_image,
)
from spoon_agent.models.domain import Artifact, PlanGraph, Step, Task
from spoon_agent.worker.sandbox import resolve_docker_backend

logger = logging.getLogger(__name__)

DEFAULT_REQUIRED_SECTIONS = ["## 结论", "## 参考"]
CITATION_PATTERN = re.compile(r"https?://\S+|\[\d+\]")
# Verification reads the whole report into memory; a worker pointing an artifact
# at a huge file must not be able to exhaust the orchestrator.
MAX_ARTIFACT_TEXT_BYTES = 10 * 1024 * 1024

NO_RUNNER_EXIT_CODE = 127
NO_RUNNER_REASON = (
    "no sandbox command runner configured; acceptance commands are never "
    "executed on the gateway host, so this task cannot be verified"
)
SANDBOX_UNAVAILABLE_EXIT_CODE = 125
# A failed acceptance command's output is kept only as far as it stays useful in
# an event payload and a log line; pytest tracebacks run to megabytes.
MAX_DIAGNOSTIC_OUTPUT = 2000

FailureKind = Literal[
    "command_failed", "sandbox_unavailable", "no_runner", "missing_tool", "deliverable"
]
# An infrastructure fault: the deliverable was never judged, so "code is wrong"
# and "verification could not run" must not look alike to an operator.
# `missing_tool` is the sandbox image lacking pytest/ruff, not a failing test.
INFRASTRUCTURE_KINDS = frozenset({"sandbox_unavailable", "no_runner", "missing_tool"})

# Binaries the default allowlist expects. Only these are eligible for the
# in-sandbox pip bootstrap; anything else missing stays a missing-tool fault.
_BOOTSTRAP_PACKAGES = {"pytest": "pytest", "ruff": "ruff"}


@dataclass(frozen=True)
class VerificationFailure:
    """Why one verification said no: the command, its exit code and its output."""

    kind: FailureKind
    reason: str
    command: str | None = None
    exit_code: int | None = None
    output: str = ""

    @property
    def infrastructure(self) -> bool:
        return self.kind in INFRASTRUCTURE_KINDS

    def as_payload(self) -> dict[str, Any]:
        """Event payload fragment, so consumers need no access to server logs."""
        detail: dict[str, Any] = {"kind": self.kind, "reason": self.reason}
        if self.command is not None:
            detail["command"] = self.command
        if self.exit_code is not None:
            detail["exit_code"] = self.exit_code
        if self.output:
            detail["output"] = self.output
        return {"verification": detail}


_FAILURE: ContextVar[VerificationFailure | None] = ContextVar(
    "spoon_agent_verification_failure", default=None
)


def record_verification_failure(failure: VerificationFailure) -> None:
    """Publish why verification failed to the caller in the same context.

    `verify_*` returns a bool, a protocol the scheduler, both verifiers and many
    tests depend on. A ContextVar carries the detail alongside it without
    widening that signature, and because every step runs in its own asyncio task
    — each with its own copy of the context — concurrent tasks cannot see each
    other's failure.
    """
    _FAILURE.set(failure)
    log = logger.error if failure.infrastructure else logger.warning
    log(
        "verification failed (%s): %s | exit_code=%s | output: %s",
        failure.kind, failure.reason, failure.exit_code, failure.output or "(empty)",
    )


def last_verification_failure() -> VerificationFailure | None:
    return _FAILURE.get()


def clear_verification_failure() -> None:
    _FAILURE.set(None)


def _truncate_output(output: str) -> str:
    if len(output) <= MAX_DIAGNOSTIC_OUTPUT:
        return output
    # The tail is what a failing test run ends with, so keep that half.
    head = output[: MAX_DIAGNOSTIC_OUTPUT // 2]
    tail = output[-MAX_DIAGNOSTIC_OUTPUT // 2 :]
    return f"{head}\n... truncated {len(output) - MAX_DIAGNOSTIC_OUTPUT} chars ...\n{tail}"


class VerificationError(RuntimeError):
    """Raised when acceptance commands are not permitted by server policy."""


class ArtifactPathError(ValueError):
    """An artifact path cannot be read as a file inside the task workspace."""


class ArtifactOutsideWorkspace(ArtifactPathError):
    """The path resolves outside the task's workspace directory."""


class ArtifactNotFound(ArtifactPathError):
    """The path does not exist or is not a regular file."""


def resolve_artifact_path(artifact: Artifact, task: Task) -> Path:
    """Resolve an artifact to a regular file inside the task's workspace.

    Artifact paths are declared by workers, so they are untrusted input: the
    containment check runs on the resolved path, which also rejects a symlink
    inside the workspace that points outside it. A task without a workspace has
    no readable artifacts at all.
    """
    workspace = (task.workspace_dir or "").strip()
    if not workspace:
        raise ArtifactOutsideWorkspace(f"task {task.id} has no workspace_dir")
    root = Path(workspace).expanduser().resolve()
    path = Path(artifact.path).expanduser().resolve()
    if not path.is_relative_to(root):
        raise ArtifactOutsideWorkspace(f"{artifact.path} escapes the task workspace")
    if not path.is_file():
        raise ArtifactNotFound(f"{artifact.path} is not a regular file")
    return path


@dataclass
class CommandResult:
    exit_code: int
    output: str
    # False when the command never reached a shell: the sentinel exit codes below
    # then describe our own failure, not the program's.
    executed: bool = True


class CommandRunner(Protocol):
    """Executes one acceptance command; implementations must run it in the sandbox."""

    async def run(self, command: str, cwd: str) -> CommandResult: ...


class UnavailableCommandRunner:
    """Default runner: reports failure rather than touching the host shell."""

    async def run(self, command: str, cwd: str) -> CommandResult:
        return CommandResult(
            exit_code=NO_RUNNER_EXIT_CODE, output=NO_RUNNER_REASON, executed=False
        )


class SandboxCommandRunner:
    """Runs acceptance commands inside the task's docker sandbox.

    `docker_backend_spec` names the container after the workspace, so this
    attaches to the very sandbox the workers ran in: the commands see the
    produced files and whatever the steps installed. nano-harness' `execute`
    is synchronous, hence the thread hops. A sandbox that cannot be started
    fails closed — verification reports failure instead of passing silently.
    """

    def __init__(
        self,
        *,
        timeout_seconds: int = 600,
        backend_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._timeout = timeout_seconds
        self._backend_factory = backend_factory

    def _resolve(self, cwd: str) -> Any:
        # Shared with SandboxReclaimer: verification and reclamation must
        # address the very same container.
        return resolve_docker_backend(cwd)

    async def run(self, command: str, cwd: str) -> CommandResult:
        factory = self._backend_factory or self._resolve
        try:
            backend = await asyncio.to_thread(factory, cwd)
        except Exception as exc:
            return CommandResult(
                exit_code=SANDBOX_UNAVAILABLE_EXIT_CODE,
                output=f"sandbox unavailable, command was not executed: {exc}",
                executed=False,
            )
        try:
            response = await asyncio.to_thread(backend.execute, command, timeout=self._timeout)
        except Exception as exc:
            return CommandResult(
                exit_code=SANDBOX_UNAVAILABLE_EXIT_CODE,
                output=f"command could not be executed in the sandbox: {exc}",
                executed=False,
            )
        finally:
            # Detach the wrapper; the named container stays up for later steps.
            with suppress(Exception):
                await asyncio.to_thread(backend.close)
        return CommandResult(exit_code=int(response.exit_code), output=str(response.output))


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
        self,
        runner: CommandRunner | None = None,
        policy: CommandPolicy | None = None,
        *,
        bootstrap: bool = False,
    ) -> None:
        self._runner = runner or UnavailableCommandRunner()
        self._policy = policy or CommandPolicy()
        # Off unless the operator's serve wiring turns it on. Unit tests that
        # assert the exact command list must not grow probe or pip calls.
        self._bootstrap = bootstrap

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
        commands = self._commands(task)
        if self._bootstrap:
            missing = await ensure_acceptance_tools(self._runner, task, commands)
            if missing is not None:
                record_verification_failure(missing)
                return False
        for command in commands:
            result = await self._runner.run(command, cwd)
            if result.exit_code != 0:
                record_verification_failure(command_failure(task, command, result))
                return False
        return True


def _executable(command: str) -> str:
    try:
        token = shlex.split(command)[0]
    except ValueError:
        token = command.split()[0] if command.split() else command
    return Path(token).name


def _looks_like_missing_executable(command: str, output: str) -> bool:
    text = output.lower()
    binary = _executable(command).lower()
    return (
        "command not found" in text
        or f"{binary}: not found" in text
        or "no module named" in text
    )


def _missing_tool_reason(binaries: list[str]) -> str:
    names = ", ".join(binaries)
    image = current_sandbox_image()
    return (
        f"sandbox image {image!r} does not provide {names}. "
        f"This is a missing tool, not a failing test. "
        f"Build docker/sandbox/Dockerfile and set "
        f"SPOON_SANDBOX_IMAGE={RECOMMENDED_SANDBOX_IMAGE}, "
        f"or leave SPOON_SANDBOX_BOOTSTRAP_TOOLS on so the sandbox can "
        f"pip-install them (the container needs network for that)."
    )


async def ensure_acceptance_tools(
    runner: CommandRunner, task: Task, commands: list[str]
) -> VerificationFailure | None:
    """Install pytest/ruff inside the sandbox when the allowlist needs them.

    Returns a failure when the tools are missing and cannot be installed.
    Never runs on the host: `runner` is the sandbox runner the verifier was given.
    The caller decides whether bootstrap is enabled for this verifier.
    """
    cwd = task.workspace_dir or "."
    missing: list[str] = []
    for command in commands:
        binary = _executable(command)
        if binary not in _BOOTSTRAP_PACKAGES:
            continue
        probe = await runner.run(f"command -v {binary}", cwd)
        if not probe.executed:
            return command_failure(task, command, probe)
        if probe.exit_code != 0:
            missing.append(binary)
    if not missing:
        return None
    packages = " ".join(_BOOTSTRAP_PACKAGES[name] for name in dict.fromkeys(missing))
    install = f"python -m pip install --disable-pip-version-check -q {packages}"
    installed = await runner.run(install, cwd)
    if not installed.executed or installed.exit_code != 0:
        return VerificationFailure(
            kind="missing_tool",
            reason=_missing_tool_reason(missing),
            command=install,
            exit_code=installed.exit_code,
            output=_truncate_output(installed.output),
        )
    still = []
    for binary in dict.fromkeys(missing):
        probe = await runner.run(f"command -v {binary}", cwd)
        if probe.exit_code != 0:
            still.append(binary)
    if still:
        return VerificationFailure(
            kind="missing_tool",
            reason=_missing_tool_reason(still),
            command=install,
            exit_code=installed.exit_code,
            output=_truncate_output(installed.output),
        )
    return None


def command_failure(task: Task, command: str, result: CommandResult) -> VerificationFailure:
    """Describe one failing acceptance command well enough to debug it remotely.

    `executed=False` is only ever set by this module's runners, so the sentinel
    codes cannot be confused with a command that really ran and failed with 125
    or 127 inside the sandbox — which is exactly how a missing `pytest` binary
    once looked like a code defect.
    """
    output = _truncate_output(result.output)
    if result.executed and _looks_like_missing_executable(command, result.output):
        return VerificationFailure(
            kind="missing_tool",
            reason=_missing_tool_reason([_executable(command)]),
            command=command,
            exit_code=result.exit_code,
            output=output,
        )
    if result.executed:
        return VerificationFailure(
            kind="command_failed",
            reason=f"acceptance command exited {result.exit_code}: {command}",
            command=command,
            exit_code=result.exit_code,
            output=output,
        )
    if result.exit_code == NO_RUNNER_EXIT_CODE:
        reason = f"no sandbox command runner is configured, so {command!r} was never executed"
    else:
        reason = f"the task sandbox is unavailable, so {command!r} was never executed"
    return VerificationFailure(
        kind="no_runner" if result.exit_code == NO_RUNNER_EXIT_CODE else "sandbox_unavailable",
        reason=f"{reason}; task {task.id} cannot be verified",
        command=command,
        exit_code=result.exit_code,
        output=output,
    )


class ResearchVerifier:
    """Verifies deep-research reports: on-disk artifact, sections, citations."""

    def __init__(self, required_sections: list[str] | None = None) -> None:
        self._required_sections = (
            required_sections if required_sections is not None else DEFAULT_REQUIRED_SECTIONS
        )

    async def verify_step(self, task: Task, step: Step, artifacts: list[Artifact]) -> bool:
        if step.worker_role != "writer":
            return True
        return self._verify_any(task, artifacts, f"step {step.id} declared no report artifact")

    async def verify_task(self, task: Task, plan: PlanGraph, artifacts: list[Artifact]) -> bool:
        report_names = task.metadata.get("report_names", ["report"])
        candidates = [
            a
            for a in artifacts
            if any(name in a.name.lower() for name in report_names)
            or a.mime_type in ("text/markdown", "text/plain")
        ]
        return self._verify_any(task, candidates, "no artifact looks like a report")

    def _verify_any(self, task: Task, artifacts: Sequence[Artifact], empty_reason: str) -> bool:
        problems: list[str] = []
        for artifact in artifacts:
            problem = self._problem(task, artifact)
            if problem is None:
                return True
            problems.append(f"{artifact.name}: {problem}")
        record_verification_failure(
            VerificationFailure(
                kind="deliverable",
                reason="; ".join(problems) if problems else empty_reason,
            )
        )
        return False

    def _problem(self, task: Task, artifact: Artifact) -> str | None:
        """Why this artifact is not an acceptable report; None when it is one."""
        try:
            path = resolve_artifact_path(artifact, task)
        except ArtifactOutsideWorkspace as exc:
            return f"path escapes the task workspace ({exc})"
        except ArtifactNotFound as exc:
            return f"not a regular file ({exc})"
        except OSError as exc:
            return f"cannot be read ({exc})"
        try:
            size = path.stat().st_size
            if size > MAX_ARTIFACT_TEXT_BYTES:
                return f"too large to verify ({size} bytes)"
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"cannot be read ({exc})"
        if not content.strip():
            return "is empty"
        missing = [s for s in self._required_sections if s not in content]
        if missing:
            return f"missing required sections {missing}"
        if not CITATION_PATTERN.search(content):
            return "carries no traceable citation"
        return None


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

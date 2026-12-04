"""Worker profiles and baseline runtime configuration for spoon-agent."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha1
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class SandboxType(StrEnum):
    """Backend spec types accepted by `nano_harness.backends.resolve_backend`.

    Values must stay in sync with nano-harness `_BUILTIN_TYPES`; an unknown
    string raises ValueError at resolve time. bwrap is not a spec type — it is
    selected automatically inside `local_shell` when available.
    """

    DOCKER = "docker"
    OPENSANDBOX = "opensandbox"
    LOCAL_SHELL = "local_shell"


@dataclass(frozen=True)
class ModelEndpoint:
    """OpenAI-compatible endpoint used for planning and worker model calls."""

    base_url: str
    api_key: str
    model: str
    provider_id: str = "spoon"

    @property
    def model_ref(self) -> str:
        """`<provider_id>/<model_id>` form used by nano-harness model selection."""
        return f"{self.provider_id}/{self.model}"


# Public image the sandbox can pull without a local build. It does not contain
# pytest or ruff; acceptance bootstraps those when the container has network,
# or the operator points SPOON_SANDBOX_IMAGE at the image built from
# docker/sandbox/Dockerfile.
DEFAULT_SANDBOX_IMAGE = "python:3.12-slim"
RECOMMENDED_SANDBOX_IMAGE = "spoon-agent-sandbox:py312"

# Bootstrap stays off until the process configures it. Unit tests that assert
# the exact command list must not grow probe/pip calls they did not ask for.
_sandbox_image: ContextVar[str] = ContextVar("spoon_sandbox_image", default=DEFAULT_SANDBOX_IMAGE)
_sandbox_bootstrap: ContextVar[bool] = ContextVar("spoon_sandbox_bootstrap", default=False)


def current_sandbox_image() -> str:
    return _sandbox_image.get()


def sandbox_bootstrap_enabled() -> bool:
    return _sandbox_bootstrap.get()


def configure_sandbox(*, image: str, bootstrap_tools: bool) -> None:
    """Apply the process-wide sandbox image and acceptance-tool bootstrap."""
    _sandbox_image.set(image)
    _sandbox_bootstrap.set(bootstrap_tools)


def docker_backend_spec(
    workspace_dir: str, *, allow_network: bool = False, image: str | None = None
) -> dict[str, Any]:
    """Docker backend spec binding the host workspace at the same container path.

    nano-harness does not bind-mount `workspace_dir` by default, so without this
    mount worker output would live only in the container filesystem: the
    artifacts API reads host paths and the verifier runs its own sandbox, so
    neither could see it. The bind target is the resolved path because that is
    exactly what DockerSandbox uses as the in-container workspace root, which
    keeps host and container paths identical.

    The container is named after the workspace and kept alive on close, so every
    step of a task and its acceptance commands share one sandbox — files, and
    dependencies installed along the way.
    """
    workspace = str(Path(workspace_dir).expanduser().resolve())
    return {
        "type": SandboxType.DOCKER.value,
        "image": image or current_sandbox_image(),
        "allow_network": allow_network,
        "volumes": {workspace: {"bind": workspace, "mode": "rw"}},
        "sandbox_scope": "fixed",
        "sandbox_id": f"spoon_ws_{sha1(workspace.encode()).hexdigest()[:16]}",
    }


# Built-in nano-harness tool names a profile allowlist can hide. An allowlist
# also denies every name in this set that it does not mention; `denied_tools`
# is applied on top, so a denied name stays hidden even if it was allowed.
KNOWN_HARNESS_TOOLS: frozenset[str] = frozenset(
    {
        "ls",
        "read_file",
        "glob",
        "grep",
        "write_file",
        "edit_file",
        "execute",
        "bash",
        "task",
        "write_todos",
        "ask_user_question",
        "delete_file",
        "web_fetch",
        "current_time",
    }
)

READ_ONLY_TOOLS: tuple[str, ...] = ("ls", "read_file", "glob", "grep", "current_time")


class WorkerProfile(BaseModel):
    """Role template translated into nano-harness HarnessAgentConfig at runtime."""

    role: str
    description: str
    sandbox: SandboxType = SandboxType.DOCKER
    conversation_mode: str = "craft"
    model: str | None = None
    skills: list[str] = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)
    allow_network: bool = True
    require_hitl: bool = False
    # None means "no allowlist" (only denied_tools apply). A list is a hard
    # allowlist mapped onto HarnessAgentConfig.tools_disabled.
    allowed_tools: list[str] | None = None
    denied_tools: list[str] = Field(default_factory=list)


def tools_disabled_for(profile: WorkerProfile) -> frozenset[str]:
    """Tool names nano-harness must hide from this profile's model."""
    denied = {name.strip() for name in profile.denied_tools if name.strip()}
    if profile.allowed_tools is not None:
        allowed = {name.strip() for name in profile.allowed_tools if name.strip()}
        denied |= set(KNOWN_HARNESS_TOOLS) - allowed
    return frozenset(denied)


def visible_tools(profile: WorkerProfile, available: list[str]) -> list[str]:
    """Tools that remain after the profile allow/deny lists, order preserved.

    An allowlist is exhaustive for the names handed in: anything not listed is
    hidden, including tools this process has not catalogued. `denied_tools`
    still wins over the allowlist.
    """
    denied = {name.strip() for name in profile.denied_tools if name.strip()}
    if profile.allowed_tools is not None:
        allowed = {name.strip() for name in profile.allowed_tools if name.strip()}
        return [name for name in available if name in allowed and name not in denied]
    return [name for name in available if name not in denied]


# Operator-controlled allowlist of acceptance commands. Task metadata may only
# select from these; it can never introduce a new one.
DEFAULT_VERIFY_COMMANDS: tuple[str, ...] = ("pytest -q", "ruff check .")


DEFAULT_PROFILES: dict[str, WorkerProfile] = {
    "researcher": WorkerProfile(
        role="researcher",
        description="Deep web research, browser navigation, and evidence gathering.",
        sandbox=SandboxType.DOCKER,
        conversation_mode="craft",
        allow_network=True,
    ),
    "writer": WorkerProfile(
        role="writer",
        description="Synthesize verified evidence into structured reports and artifacts.",
        sandbox=SandboxType.DOCKER,
        conversation_mode="craft",
        allow_network=False,
    ),
    "coder": WorkerProfile(
        role="coder",
        description="Repository analysis, implementation, and test execution in sandbox.",
        sandbox=SandboxType.DOCKER,
        conversation_mode="craft",
        allow_network=True,
    ),
    "verifier": WorkerProfile(
        role="verifier",
        description="Independent verification of tests, lints, and deliverable integrity.",
        sandbox=SandboxType.DOCKER,
        conversation_mode="craft",
        allow_network=False,
    ),
    "critic": WorkerProfile(
        role="critic",
        description="Read-only review. Cannot write files or run commands.",
        sandbox=SandboxType.DOCKER,
        # Ask mode is nano-harness' execution-time allowlist: unknown tools are
        # rejected, not merely omitted from the prompt.
        conversation_mode="ask",
        allow_network=False,
        allowed_tools=list(READ_ONLY_TOOLS),
        denied_tools=["execute", "bash", "write_file", "edit_file", "task", "delete_file"],
    ),
    "synthesizer": WorkerProfile(
        role="synthesizer",
        description="Read the other perspectives' artifacts and write one conclusion.",
        sandbox=SandboxType.DOCKER,
        conversation_mode="craft",
        allow_network=False,
        allowed_tools=[*READ_ONLY_TOOLS, "write_file", "edit_file"],
        denied_tools=["execute", "bash", "task", "delete_file"],
    ),
}

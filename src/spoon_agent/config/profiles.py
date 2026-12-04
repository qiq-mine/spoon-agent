"""Worker profiles and baseline runtime configuration for spoon-agent."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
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


def docker_backend_spec(workspace_dir: str, *, allow_network: bool = False) -> dict[str, Any]:
    """Docker backend spec binding the host workspace at the same container path.

    nano-harness does not bind-mount `workspace_dir` by default, so without this
    mount worker output would live only in the container filesystem: the
    artifacts API reads host paths and the verifier runs in its own container,
    so neither could see it. Binding at the identical path means no translation
    is needed between host and container paths.
    """
    return {
        "type": SandboxType.DOCKER.value,
        "allow_network": allow_network,
        "volumes": {workspace_dir: {"bind": workspace_dir, "mode": "rw"}},
    }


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
}

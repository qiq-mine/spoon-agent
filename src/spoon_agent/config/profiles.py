"""Worker profiles and baseline runtime configuration for spoon-agent."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class SandboxType(StrEnum):
    """Supported execution isolation backends mapped to nano-harness backends."""

    DOCKER = "docker_sandbox"
    OPENSANDBOX = "opensandbox_sandbox"
    BWRAP = "bwrap_shell"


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

"""Lifecycle of the per-task docker sandbox container.

`docker_backend_spec` pins a container name derived from the workspace so every
step of a task and its acceptance commands share one sandbox — files and
installed dependencies included. nano-harness' `close()` deliberately only
detaches from such a named container, so nothing reclaims it: without an
explicit destroy once the task can no longer run, every task leaks one running
container on the host until docker runs out of resources.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from spoon_agent.config.profiles import docker_backend_spec
from spoon_agent.models.domain import Task
from spoon_agent.state.base import StateStore

logger = logging.getLogger(__name__)


def resolve_docker_backend(workspace_dir: str) -> Any:
    """Attach to the sandbox container of a workspace, creating it if absent."""
    from nano_harness.backends import resolve_backend  # noqa: PLC0415

    return resolve_backend(docker_backend_spec(workspace_dir), workspace_dir=workspace_dir)


class SandboxReclaimer:
    """Destroys a task's sandbox container once the task has reached a terminal state."""

    def __init__(self, backend_factory: Callable[[str], Any] | None = None) -> None:
        self._backend_factory = backend_factory

    async def destroy(self, workspace_dir: str | None) -> bool:
        """Stop and remove the container backing `workspace_dir`.

        Returns whether a container was destroyed. Failures are logged and
        swallowed: a leaked container is an operator problem, but it must never
        turn a finished task into a failed one.
        """
        if not workspace_dir:
            return False
        factory = self._backend_factory or resolve_docker_backend
        try:
            # nano-harness talks to the docker SDK synchronously.
            backend = await asyncio.to_thread(factory, workspace_dir)
            await asyncio.to_thread(backend.destroy)
        except Exception:  # noqa: BLE001 - reclamation must not break the terminal state
            logger.warning(
                "sandbox for workspace %s was not destroyed", workspace_dir, exc_info=True
            )
            return False
        logger.info("destroyed the sandbox container of workspace %s", workspace_dir)
        return True

    async def destroy_for_task(self, state: StateStore, task: Task) -> bool:
        """Reclaim the sandbox of a task that has reached a terminal state.

        A task with a pending human decision keeps its container: the command
        an operator approves has to run in the same sandbox the worker step
        used, so reclamation waits for the task to be truly finished.
        """
        if not task.workspace_dir:
            return False
        if await state.count_pending_hitl(task.id):
            logger.info(
                "task %s still awaits a human decision; keeping its sandbox", task.id
            )
            return False
        return await self.destroy(task.workspace_dir)

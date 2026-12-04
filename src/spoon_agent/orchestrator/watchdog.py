"""Stall and repeated-tool-failure detection for a running step.

The scheduler owns interruption: this module only decides that a step should
stop, and says why. A stall is silence longer than `stall_timeout_seconds`.
A loop is the same tool call returning the same error `loop_limit` times in a
row. Neither is a failing test; both are a reason to stop the worker.
"""

from __future__ import annotations

import json
from typing import Any

from spoon_agent.models.domain import Event

DEFAULT_LOOP_LIMIT = 3


def tool_error_fingerprint(event: Event) -> str | None:
    """Stable signature of a failed tool result, or None when this event is not one."""
    if event.event_type != "worker.tool_result":
        return None
    payload = event.payload or {}
    error = payload.get("error")
    failed = bool(error) or payload.get("is_error") is True or payload.get("status") == "error"
    if not failed:
        return None
    signature = {
        "tool": payload.get("name") or payload.get("tool") or "",
        "args": payload.get("args") if "args" in payload else payload.get("input"),
        "error": error if error else payload.get("text") or payload.get("content") or "",
    }
    return json.dumps(signature, sort_keys=True, default=_json_default)


def _json_default(value: Any) -> str:
    return str(value)


class StepWatch:
    """Remembers the recent failed tool calls of one step."""

    def __init__(self, loop_limit: int = DEFAULT_LOOP_LIMIT) -> None:
        self._limit = loop_limit
        self._recent: list[str] = []

    def observe(self, event: Event) -> str | None:
        """Return a loop reason when the same failure just repeated, else None."""
        fingerprint = tool_error_fingerprint(event)
        if fingerprint is None:
            return None
        self._recent.append(fingerprint)
        tail = self._recent[-self._limit :]
        if len(tail) == self._limit and len(set(tail)) == 1:
            return (
                f"loop: the same tool call failed {self._limit} times with the same error "
                f"({fingerprint})"
            )
        return None


def stall_reason(stall_timeout_seconds: float) -> str:
    return f"stall: no worker events for {stall_timeout_seconds}s"

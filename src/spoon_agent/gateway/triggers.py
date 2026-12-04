"""Pre-routing filter for external events. No model calls.

Drops event types this gateway does not handle, callers that are not allowed
to open work, and payloads already seen in this process. What remains is safe
to turn into a Task.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

DEFAULT_TRIGGER_TYPES = frozenset(
    {"issue.opened", "issue.comment", "im.message", "work.requested"}
)


@dataclass(frozen=True)
class InboundEvent:
    """One external event a channel wants to turn into a task."""

    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    authorized: bool = True
    dedupe_key: str | None = None


@dataclass(frozen=True)
class TriggerDecision:
    accept: bool
    reason: str


class TriggerFilter:
    """In-process allowlist, authorization bit, and payload dedupe."""

    def __init__(self, allowed_types: frozenset[str] | set[str] | None = None) -> None:
        self._allowed = frozenset(allowed_types or DEFAULT_TRIGGER_TYPES)
        self._seen: set[str] = set()

    def evaluate(self, event: InboundEvent) -> TriggerDecision:
        if event.event_type not in self._allowed:
            return TriggerDecision(False, f"event type {event.event_type!r} is not routed")
        if not event.authorized:
            return TriggerDecision(False, "caller is not permitted to open a task")
        key = event.dedupe_key or _payload_key(event)
        if key in self._seen:
            return TriggerDecision(False, "duplicate payload")
        self._seen.add(key)
        return TriggerDecision(True, "accepted")


def _payload_key(event: InboundEvent) -> str:
    raw = json.dumps(
        {"event_type": event.event_type, "payload": event.payload},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()

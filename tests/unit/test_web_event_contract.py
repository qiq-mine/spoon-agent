"""Contract tests between the SSE wire format and the workbench client.

The gateway emits every event as a *named* SSE event (`event: <type>`), and a
browser only delivers those to a listener registered under that exact name. A
type the client forgot to register is therefore dropped without a trace — which
is how `artifact.created` went unnoticed until artifacts only showed up at the
end of a task. These tests read both sides of the wire from source so the lists
cannot drift again.
"""

from __future__ import annotations

import re
from pathlib import Path

from spoon_agent.orchestrator.linear import TERMINAL_EVENT_TYPES
from spoon_agent.worker.runner import HITL_RESOLVED_EVENT, HITL_WAITING_EVENT

REPO_ROOT = Path(__file__).resolve().parents[2]
API_TS = REPO_ROOT / "web" / "src" / "api.ts"
APP_TSX = REPO_ROOT / "web" / "src" / "App.tsx"

EVENT_LITERAL = re.compile(r'"((?:task|step|worker|hitl|artifact|plan)\.[a-z_]+)"')

# DAGScheduler consumes these to pause and re-arm the step clock; they are never
# published to the bus, so the client must not listen for them.
NOT_PUBLISHED = frozenset({HITL_WAITING_EVENT, HITL_RESOLVED_EVENT})


def _published_events() -> set[str]:
    found: set[str] = set()
    for path in sorted((REPO_ROOT / "src").rglob("*.py")):
        found.update(EVENT_LITERAL.findall(path.read_text(encoding="utf-8")))
    return found - NOT_PUBLISHED


def _ts_array(source: str, name: str) -> str:
    match = re.search(rf"\b{name} = (?:new Set\()?\[(.*?)\]", source, re.S)
    assert match is not None, f"{name} not found in web/src/api.ts"
    return match.group(1)


def _ts_set(source: str, name: str) -> set[str]:
    return set(re.findall(r"'([^']+)'", _ts_array(source, name)))


def test_the_client_subscribes_to_every_event_the_backend_publishes() -> None:
    subscribed = _ts_set(API_TS.read_text(encoding="utf-8"), "KNOWN_EVENT_TYPES")
    missing = _published_events() - subscribed
    assert not missing, (
        f"the workbench drops these SSE events: {sorted(missing)} "
        "(add them to KNOWN_EVENT_TYPES in web/src/api.ts)"
    )


def test_the_client_has_no_listener_for_an_event_nobody_publishes() -> None:
    subscribed = _ts_set(API_TS.read_text(encoding="utf-8"), "KNOWN_EVENT_TYPES")
    stale = subscribed - _published_events()
    assert not stale, f"no backend code publishes: {sorted(stale)}"


def test_terminal_events_agree_across_the_wire() -> None:
    """The client closes the stream on these; the gateway stops sending after them."""
    assert _ts_set(API_TS.read_text(encoding="utf-8"), "TERMINAL_EVENTS") == set(
        TERMINAL_EVENT_TYPES
    )


def test_a_new_artifact_refreshes_the_list_before_the_task_ends() -> None:
    api = API_TS.read_text(encoding="utf-8")
    body = _ts_array(api, "ARTIFACT_REFRESH_EVENTS")
    assert "artifact.created" in _ts_set(api, "ARTIFACT_REFRESH_EVENTS")
    assert "...TERMINAL_EVENTS" in body, "terminal events must still refresh artifacts"

    app = APP_TSX.read_text(encoding="utf-8")
    assert re.search(
        r"ARTIFACT_REFRESH_EVENTS\.has\(ev\.event_type\)\)\s*\{\s*"
        r"void listArtifacts\(taskId\)",
        app,
    ), "App.tsx must re-fetch artifacts on ARTIFACT_REFRESH_EVENTS"


def test_status_changing_events_refresh_the_task_snapshot() -> None:
    refresh = _ts_set(API_TS.read_text(encoding="utf-8"), "TASK_REFRESH_EVENTS")
    assert {"task.verifying", "task.replanning", "step.cancelled"} <= refresh
    app = APP_TSX.read_text(encoding="utf-8")
    assert re.search(
        r"TASK_REFRESH_EVENTS\.has\(ev\.event_type\)", app
    ), "App.tsx must re-fetch the task on TASK_REFRESH_EVENTS"

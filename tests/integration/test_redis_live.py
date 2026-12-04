"""Real Redis round-trip. Skipped unless SPOON_REDIS_URL points at a server.

`tests/unit/test_redis_bus.py` uses an in-memory stand-in. That stand-in cannot
see a bad stream id the way Redis does, so this test is the one that talks to
Redis itself.
"""

from __future__ import annotations

import os

import pytest

from spoon_agent.models.domain import Event

pytest.importorskip("redis")


@pytest.mark.skipif(
    not os.environ.get("SPOON_REDIS_URL"),
    reason="needs a real Redis at SPOON_REDIS_URL; FakeRedis does not replace this",
)
async def test_publish_and_replay_against_redis() -> None:
    from spoon_agent.state.redis_bus import RedisEventBus

    bus = RedisEventBus(os.environ["SPOON_REDIS_URL"])
    await bus.init()
    try:
        event = Event(task_id="redis-live", event_type="task.started", payload={"goal": "ping"})
        published = await bus.publish(event)
        seen = []
        async for item in bus.subscribe(event.task_id, 0):
            seen.append(item)
            break
        assert seen[0].seq == published.seq
        assert seen[0].payload["goal"] == "ping"
    finally:
        await bus.aclose()

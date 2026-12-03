"""Cluster-mode EventBus backed by Redis Streams.

A global INCR key provides the monotonic integer `seq` used as the stream
entry ID (`<seq>-0`), so `subscribe(after_seq)` can resume with XRANGE
replay followed by blocking XREAD for live tailing.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from spoon_agent.models.domain import Event

SEQ_KEY = "spoon:events:seq"


def _stream_key(task_id: str) -> str:
    return f"spoon:events:{task_id}"


def _entry_to_event(entry_id: str, fields: dict) -> Event:
    data = json.loads(fields["data"])
    data["seq"] = int(entry_id.split("-")[0])
    return Event.model_validate(data)


class RedisEventBus:
    """EventBus implementation for multi-instance API/worker deployments."""

    def __init__(self, redis_url: str = "redis://localhost:6379/0", block_ms: int = 5000) -> None:
        self._url = redis_url
        self._block_ms = block_ms
        self._redis: Any = None

    async def init(self) -> None:
        if self._redis is None:
            import redis.asyncio as aioredis  # noqa: PLC0415

            self._redis = aioredis.from_url(self._url, decode_responses=True)

    async def aclose(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    @property
    def redis(self) -> Any:
        if self._redis is None:
            raise RuntimeError("RedisEventBus.init() must be awaited before use")
        return self._redis

    async def publish(self, event: Event) -> Event:
        seq = await self.redis.incr(SEQ_KEY)
        event.seq = seq
        await self.redis.xadd(
            _stream_key(event.task_id),
            {"data": event.model_dump_json()},
            id=f"{seq}-0",
        )
        return event

    def subscribe(self, task_id: str, after_seq: int = 0) -> AsyncIterator[Event]:
        key = _stream_key(task_id)
        redis = self.redis
        block_ms = self._block_ms

        async def _stream() -> AsyncIterator[Event]:
            cursor = f"({after_seq}-0"
            while True:
                entries = await redis.xrange(key, min=cursor, count=256)
                for entry_id, fields in entries:
                    cursor = entry_id
                    yield _entry_to_event(entry_id, fields)
                if not entries:
                    result = await redis.xread({key: cursor}, block=block_ms, count=256)
                    if not result:
                        # Idle tick: allow cooperative cancellation while waiting.
                        await asyncio.sleep(0)
                    for _, messages in result or []:
                        for entry_id, fields in messages:
                            cursor = entry_id
                            yield _entry_to_event(entry_id, fields)

        return _stream()

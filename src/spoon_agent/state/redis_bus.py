"""Cluster-mode EventBus backed by Redis Streams.

A global INCR key provides the monotonic integer `seq` used as the stream
entry ID (`<seq>-0`), so `subscribe(after_seq)` can resume with XRANGE
replay followed by blocking XREAD for live tailing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from spoon_agent.models.domain import Event

SEQ_KEY = "spoon:events:seq"


def _stream_key(task_id: str) -> str:
    return f"spoon:events:{task_id}"


def _seq_of(entry_id: str) -> int:
    return int(entry_id.split("-")[0])


def _entry_to_event(entry_id: str, fields: dict) -> Event:
    data = json.loads(fields["data"])
    data["seq"] = _seq_of(entry_id)
    return Event.model_validate(data)


class RedisEventBus:
    """EventBus implementation for multi-instance API/worker deployments."""

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379/0",
        block_ms: int = 5000,
        read_count: int = 256,
        client: Any = None,
    ) -> None:
        self._url = redis_url
        self._block_ms = block_ms
        self._read_count = read_count
        self._redis: Any = client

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
        read_count = self._read_count

        async def _stream() -> AsyncIterator[Event]:
            last_seq = after_seq
            while True:
                # Entry ids are "<seq>-0". XRANGE bounds are inclusive, so the
                # replay cursor always asks for the seq after the last one
                # delivered; reusing the delivered id here would re-emit it
                # forever and never reach the blocking read below.
                entries = await redis.xrange(key, min=f"{last_seq + 1}-0", count=read_count)
                for entry_id, fields in entries:
                    last_seq = _seq_of(entry_id)
                    yield _entry_to_event(entry_id, fields)
                if entries:
                    continue
                # XREAD excludes the id it is given, so the same cursor works.
                result = await redis.xread({key: f"{last_seq}-0"}, block=block_ms, count=read_count)
                for _, messages in result or []:
                    for entry_id, fields in messages:
                        last_seq = _seq_of(entry_id)
                        yield _entry_to_event(entry_id, fields)

        return _stream()

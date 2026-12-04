"""Unit tests: RedisEventBus replay, pagination, live tailing and empty streams.

`FakeRedis` implements the parts of the stream contract the bus depends on,
including the two behaviours that were previously violated: XRANGE bounds are
inclusive, and XREAD rejects an exclusive `(id` cursor.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from spoon_agent.models.domain import Event
from spoon_agent.state.redis_bus import SEQ_KEY, RedisEventBus, _stream_key


def _id_tuple(entry_id: str) -> tuple[int, int]:
    major, _, minor = entry_id.partition("-")
    return int(major), int(minor or 0)


class FakeRedis:
    """In-memory stand-in for redis.asyncio covering streams and INCR."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict]]] = {}
        self.counters: dict[str, int] = {}
        self.xrange_calls = 0
        self.xread_calls = 0
        self.block_forever = False
        self._closed = False

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def xadd(self, key: str, fields: dict, id: str = "*") -> str:  # noqa: A002
        self.streams.setdefault(key, []).append((id, dict(fields)))
        return id

    async def xrange(self, key: str, min: str = "-", max: str = "+", count: int | None = None):  # noqa: A002
        self.xrange_calls += 1
        entries = self.streams.get(key, [])
        low = _id_tuple(min.lstrip("(")) if min not in ("-", "") else (0, 0)
        high = _id_tuple(max) if max not in ("+", "") else None
        out = []
        for entry_id, fields in entries:
            current = _id_tuple(entry_id)
            # XRANGE bounds are inclusive; a "(" prefix makes the bound exclusive.
            if current < low or (min.startswith("(") and current == low):
                continue
            if high is not None and current > high:
                continue
            out.append((entry_id, fields))
            if count is not None and len(out) >= count:
                break
        return out

    async def xread(
        self, streams: dict[str, str], block: int | None = None, count: int | None = None
    ):
        self.xread_calls += 1
        for key, last_id in streams.items():
            # Redis rejects the exclusive form here: "(" is XRANGE-only syntax.
            if last_id.startswith("("):
                raise ValueError(
                    f"Invalid stream ID specified as stream command argument: {last_id}"
                )
            if self.block_forever:
                await asyncio.sleep(3600)
            low = _id_tuple(last_id) if last_id not in ("$", "0", "0-0") else (0, 0)
            out = []
            for entry_id, fields in self.streams.get(key, []):
                if _id_tuple(entry_id) > low:
                    out.append((entry_id, fields))
                    if count is not None and len(out) >= count:
                        break
            if out:
                return [[key, out]]
        return None

    async def aclose(self) -> None:
        self._closed = True


def _event(task_id: str, event_type: str = "worker.token") -> Event:
    return Event(task_id=task_id, event_type=event_type, payload={"text": event_type})


def _bus(client: Any, **kwargs) -> RedisEventBus:
    return RedisEventBus(client=client, block_ms=0, **kwargs)


async def _take(iterator, n: int, timeout: float = 1.0) -> list[Event]:
    out = []
    for _ in range(n):
        out.append(await asyncio.wait_for(iterator.__anext__(), timeout))
    return out


async def test_replay_delivers_each_event_exactly_once() -> None:
    client = FakeRedis()
    bus = _bus(client)
    for i in range(3):
        await bus.publish(_event("t1", f"worker.token{i}"))

    iterator = bus.subscribe("t1")
    events = await _take(iterator, 3)
    assert [e.seq for e in events] == [1, 2, 3]

    # The regression: the cursor used to stay on the last delivered id, so the
    # next XRANGE returned it again and the loop never reached XREAD.
    client.block_forever = True
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(iterator.__anext__(), 0.05)
    assert client.xread_calls >= 1


async def test_subscribe_respects_after_seq() -> None:
    client = FakeRedis()
    bus = _bus(client)
    for _ in range(3):
        await bus.publish(_event("t1"))

    events = await _take(bus.subscribe("t1", after_seq=2), 1)
    assert [e.seq for e in events] == [3]

    client.block_forever = True
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(bus.subscribe("t1", after_seq=3).__anext__(), 0.05)


async def test_replay_paginates_beyond_a_single_read_count() -> None:
    client = FakeRedis()
    bus = _bus(client, read_count=2)
    for _ in range(5):
        await bus.publish(_event("t1"))

    events = await _take(bus.subscribe("t1"), 5)
    assert [e.seq for e in events] == [1, 2, 3, 4, 5]
    assert len({e.seq for e in events}) == 5


async def test_empty_stream_blocks_instead_of_erroring_or_spinning() -> None:
    client = FakeRedis()
    client.block_forever = True
    bus = _bus(client)

    iterator = bus.subscribe("t1")
    pending = asyncio.ensure_future(iterator.__anext__())
    await asyncio.sleep(0.02)
    assert not pending.done()
    # The old cursor form "(0-0" is invalid for XREAD; reaching it at all means
    # no replay data existed, and it must not raise.
    assert client.xread_calls == 1
    pending.cancel()
    with pytest.raises((asyncio.CancelledError, StopAsyncIteration)):
        await pending


async def test_live_events_are_delivered_after_replay() -> None:
    client = FakeRedis()
    bus = _bus(client)
    await bus.publish(_event("t1"))

    iterator = bus.subscribe("t1")
    first = await asyncio.wait_for(iterator.__anext__(), 1.0)
    assert first.seq == 1

    await bus.publish(_event("t1"))
    second = await asyncio.wait_for(iterator.__anext__(), 1.0)
    assert second.seq == 2


async def test_seq_counter_is_shared_across_streams() -> None:
    client = FakeRedis()
    bus = _bus(client)
    a = await bus.publish(_event("t1"))
    b = await bus.publish(_event("t2"))
    assert (a.seq, b.seq) == (1, 2)
    assert client.counters[SEQ_KEY] == 2
    assert _stream_key("t1") in client.streams

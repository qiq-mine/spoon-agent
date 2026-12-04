"""SQLite-backed StateStore and EventBus for local single-process mode.

Events are dual-written: persisted to the `events` table to obtain a monotonic
`seq` cursor, then broadcast to in-memory subscribers. `subscribe()` replays
history from SQLite before switching to the live stream, which lets SSE clients
reconnect with `Last-Event-ID` without losing events.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from spoon_agent.models.domain import Artifact, Event, PlanGraph, Task

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    goal TEXT NOT NULL,
    scenario TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ticket_key TEXT
);
CREATE TABLE IF NOT EXISTS plans (
    task_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    task_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    status TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (task_id, step_id)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    step_id TEXT,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, seq);
CREATE TABLE IF NOT EXISTS cancel_flags (
    task_id TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hitl_requests (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    status TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hitl_task ON hitl_requests(task_id);
"""

DEFAULT_WORKSPACE_ROOT = "~/.spoon-agent/workspaces"


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


async def _open(db_path: str | Path) -> aiosqlite.Connection:
    path = Path(db_path)
    if str(path) != ":memory:" and path.parent != Path(""):
        path.parent.mkdir(parents=True, exist_ok=True)
    # Autocommit: the state store and the event bus open separate connections to
    # the same file, and sqlite3's implicit transaction would stay open (holding
    # the single WAL write lock) if a coroutine were cancelled between an INSERT
    # and its commit — every later write would then block until busy_timeout.
    db = await aiosqlite.connect(path, isolation_level=None)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA busy_timeout=5000")
    await db.executescript(_SCHEMA)
    await _ensure_ticket_column(db)
    await db.commit()
    return db


async def _ensure_ticket_column(db: aiosqlite.Connection) -> None:
    """Add the ticket index to databases created before that column existed."""
    cursor = await db.execute("PRAGMA table_info(tasks)")
    columns = {row[1] for row in await cursor.fetchall()}
    if "ticket_key" not in columns:
        await db.execute("ALTER TABLE tasks ADD COLUMN ticket_key TEXT")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_tasks_ticket ON tasks(ticket_key)")


@asynccontextmanager
async def _atomic(db: aiosqlite.Connection) -> AsyncIterator[aiosqlite.Connection]:
    """Explicit transaction for the multi-statement writes autocommit no longer
    groups. Cancellation between BEGIN and COMMIT still strands a transaction,
    but the window is one call instead of every publish."""
    await db.execute("BEGIN")
    try:
        yield db
    except BaseException:
        with suppress(Exception):
            await db.execute("ROLLBACK")
        raise
    await db.execute("COMMIT")


class SqliteStateStore:
    """StateStore implementation persisting all entities as JSON rows in SQLite."""

    def __init__(
        self,
        db_path: str | Path = "~/.spoon-agent/spoon_agent.db",
        workspace_root: str | Path | None = None,
    ) -> None:
        self._db_path = str(Path(db_path).expanduser())
        self._workspace_root = Path(workspace_root or DEFAULT_WORKSPACE_ROOT).expanduser()
        self._db: aiosqlite.Connection | None = None
        # Concurrent callers share one connection; multi-statement writes must
        # not overlap or the second BEGIN fails inside the first transaction.
        self._write_lock = asyncio.Lock()

    async def init(self) -> None:
        if self._db is None:
            self._db = await _open(self._db_path)

    async def aclose(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("SqliteStateStore.init() must be awaited before use")
        return self._db

    # -- tasks ---------------------------------------------------------------

    async def save_task(self, task: Task) -> None:
        if not task.workspace_dir:
            workspace = self._workspace_root / task.id
            workspace.mkdir(parents=True, exist_ok=True)
            task.workspace_dir = str(workspace)
        task.updated_at = datetime.now(UTC)
        await self.db.execute(
            """INSERT INTO tasks (
                   id, status, goal, scenario, data, created_at, updated_at, ticket_key
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 status=excluded.status, goal=excluded.goal, scenario=excluded.scenario,
                 data=excluded.data, updated_at=excluded.updated_at,
                 ticket_key=excluded.ticket_key""",
            (
                task.id,
                str(task.status),
                task.goal,
                task.scenario,
                task.model_dump_json(),
                task.created_at.isoformat(),
                task.updated_at.isoformat(),
                task.ticket_key,
            ),
        )
        await self.db.commit()

    async def get_task(self, task_id: str) -> Task | None:
        cursor = await self.db.execute("SELECT data FROM tasks WHERE id = ?", (task_id,))
        row = await cursor.fetchone()
        return Task.model_validate_json(row["data"]) if row else None

    async def list_tasks(self) -> list[Task]:
        cursor = await self.db.execute("SELECT data FROM tasks ORDER BY created_at DESC")
        rows = await cursor.fetchall()
        return [Task.model_validate_json(r["data"]) for r in rows]

    async def get_active_task_by_ticket(self, ticket_key: str) -> Task | None:
        cursor = await self.db.execute(
            """SELECT data FROM tasks
               WHERE ticket_key = ? AND status NOT IN ('completed', 'failed', 'cancelled')
               ORDER BY updated_at DESC LIMIT 1""",
            (ticket_key,),
        )
        row = await cursor.fetchone()
        return Task.model_validate_json(row["data"]) if row else None

    async def get_latest_task_by_ticket(self, ticket_key: str) -> Task | None:
        cursor = await self.db.execute(
            "SELECT data FROM tasks WHERE ticket_key = ? ORDER BY updated_at DESC LIMIT 1",
            (ticket_key,),
        )
        row = await cursor.fetchone()
        return Task.model_validate_json(row["data"]) if row else None

    async def list_briefs(
        self, *, since: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["a.mime_type = ?"]
        params: list[Any] = ["application/vnd.spoon.brief+json"]
        if since:
            clauses.append("a.created_at >= ?")
            params.append(since)
        if status:
            clauses.append("t.status = ?")
            params.append(status)
        where = " AND ".join(clauses)
        cursor = await self.db.execute(
            f"""SELECT a.data AS artifact, t.status AS status
                FROM artifacts a JOIN tasks t ON t.id = a.task_id
                WHERE {where}
                ORDER BY a.created_at DESC""",
            params,
        )
        rows = await cursor.fetchall()
        return [
            {"status": row["status"], "artifact": json.loads(row["artifact"])} for row in rows
        ]

    # -- plans & steps ---------------------------------------------------------

    async def save_plan(self, plan: PlanGraph) -> None:
        async with self._write_lock, _atomic(self.db):
            await self.db.execute(
                """INSERT INTO plans (task_id, version, data) VALUES (?, ?, ?)
                   ON CONFLICT(task_id) DO UPDATE SET
                     version=excluded.version, data=excluded.data""",
                (plan.task_id, plan.version, plan.model_dump_json()),
            )
            for step in plan.steps:
                await self.db.execute(
                    """INSERT INTO steps (task_id, step_id, status, depends_on, data)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(task_id, step_id) DO UPDATE SET
                         status=excluded.status, depends_on=excluded.depends_on,
                         data=excluded.data""",
                    (
                        plan.task_id,
                        step.id,
                        str(step.status),
                        json.dumps(step.depends_on),
                        step.model_dump_json(),
                    ),
                )
            # A replan drops the failed step and any pending step it replaced;
            # their rows must go too, or the table keeps nodes no plan has.
            ids = [step.id for step in plan.steps]
            if ids:
                placeholders = ", ".join("?" * len(ids))
                await self.db.execute(
                    f"DELETE FROM steps WHERE task_id = ? AND step_id NOT IN ({placeholders})",
                    (plan.task_id, *ids),
                )
            else:
                await self.db.execute(
                    "DELETE FROM steps WHERE task_id = ?", (plan.task_id,)
                )

    async def get_plan(self, task_id: str) -> PlanGraph | None:
        cursor = await self.db.execute("SELECT data FROM plans WHERE task_id = ?", (task_id,))
        row = await cursor.fetchone()
        return PlanGraph.model_validate_json(row["data"]) if row else None

    # -- artifacts -------------------------------------------------------------

    async def save_artifact(self, artifact: Artifact) -> None:
        await self.db.execute(
            """INSERT INTO artifacts (id, task_id, step_id, name, path, mime_type, data, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, path=excluded.path,
                 mime_type=excluded.mime_type, data=excluded.data""",
            (
                artifact.id,
                artifact.task_id,
                artifact.step_id,
                artifact.name,
                artifact.path,
                artifact.mime_type,
                artifact.model_dump_json(),
                artifact.created_at.isoformat(),
            ),
        )
        await self.db.commit()

    async def list_artifacts(self, task_id: str) -> list[Artifact]:
        cursor = await self.db.execute(
            "SELECT data FROM artifacts WHERE task_id = ? ORDER BY created_at", (task_id,)
        )
        rows = await cursor.fetchall()
        return [Artifact.model_validate_json(r["data"]) for r in rows]

    async def get_artifact(self, artifact_id: str) -> Artifact | None:
        cursor = await self.db.execute("SELECT data FROM artifacts WHERE id = ?", (artifact_id,))
        row = await cursor.fetchone()
        return Artifact.model_validate_json(row["data"]) if row else None

    # -- cancellation ------------------------------------------------------------

    async def request_cancel(self, task_id: str) -> None:
        await self.db.execute(
            """INSERT INTO cancel_flags (task_id, requested_at) VALUES (?, ?)
               ON CONFLICT(task_id) DO NOTHING""",
            (task_id, _utcnow_iso()),
        )
        await self.db.commit()

    async def is_cancelled(self, task_id: str) -> bool:
        cursor = await self.db.execute(
            "SELECT 1 FROM cancel_flags WHERE task_id = ?", (task_id,)
        )
        return await cursor.fetchone() is not None

    async def clear_cancel(self, task_id: str) -> None:
        await self.db.execute("DELETE FROM cancel_flags WHERE task_id = ?", (task_id,))
        await self.db.commit()

    # -- HITL ------------------------------------------------------------------

    async def save_hitl_request(
        self, request_id: str, task_id: str, step_id: str | None, data: dict[str, Any]
    ) -> None:
        await self.db.execute(
            """INSERT INTO hitl_requests (id, task_id, step_id, status, data, created_at)
               VALUES (?, ?, ?, 'pending', ?, ?)
               ON CONFLICT(id) DO UPDATE SET status=excluded.status, data=excluded.data""",
            (request_id, task_id, step_id, json.dumps(data), _utcnow_iso()),
        )
        await self.db.commit()

    async def get_hitl_request(self, request_id: str) -> dict[str, Any] | None:
        cursor = await self.db.execute(
            "SELECT id, task_id, step_id, status, data FROM hitl_requests WHERE id = ?",
            (request_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "step_id": row["step_id"],
            "status": row["status"],
            "data": json.loads(row["data"]),
        }

    async def resolve_hitl_request(
        self, request_id: str, status: str, decision: dict[str, Any] | None = None
    ) -> None:
        if decision is None:
            await self.db.execute(
                "UPDATE hitl_requests SET status = ? WHERE id = ?", (status, request_id)
            )
        else:
            # The decision is stored with the request so a worker waiting in
            # another process can read back what was approved.
            cursor = await self.db.execute(
                "SELECT data FROM hitl_requests WHERE id = ?", (request_id,)
            )
            row = await cursor.fetchone()
            data = json.loads(row["data"]) if row is not None else {}
            data["decision"] = decision
            await self.db.execute(
                "UPDATE hitl_requests SET status = ?, data = ? WHERE id = ?",
                (status, json.dumps(data), request_id),
            )
        await self.db.commit()

    async def count_pending_hitl(self, task_id: str) -> int:
        cursor = await self.db.execute(
            "SELECT COUNT(*) FROM hitl_requests WHERE task_id = ? AND status = 'pending'",
            (task_id,),
        )
        row = await cursor.fetchone()
        return int(row[0]) if row is not None else 0


class SqliteEventBus:
    """EventBus with SQLite persistence (monotonic seq) plus in-memory fan-out."""

    def __init__(self, db_path: str | Path = "~/.spoon-agent/spoon_agent.db") -> None:
        self._db_path = str(Path(db_path).expanduser())
        self._db: aiosqlite.Connection | None = None
        self._subscribers: dict[str, list[asyncio.Queue[Event]]] = defaultdict(list)

    async def init(self) -> None:
        if self._db is None:
            self._db = await _open(self._db_path)

    async def aclose(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("SqliteEventBus.init() must be awaited before use")
        return self._db

    async def publish(self, event: Event) -> Event:
        cursor = await self.db.execute(
            """INSERT INTO events (id, task_id, step_id, event_type, payload, timestamp)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                event.id,
                event.task_id,
                event.step_id,
                event.event_type,
                json.dumps(event.payload),
                event.timestamp.isoformat(),
            ),
        )
        await self.db.commit()
        event.seq = cursor.lastrowid or 0
        for queue in self._subscribers.get(event.task_id, []):
            queue.put_nowait(event.model_copy())
        return event

    async def _replay(self, task_id: str, after_seq: int) -> list[Event]:
        cursor = await self.db.execute(
            """SELECT seq, id, task_id, step_id, event_type, payload, timestamp
               FROM events WHERE task_id = ? AND seq > ? ORDER BY seq""",
            (task_id, after_seq),
        )
        rows = await cursor.fetchall()
        return [
            Event(
                seq=r["seq"],
                id=r["id"],
                task_id=r["task_id"],
                step_id=r["step_id"],
                event_type=r["event_type"],
                payload=json.loads(r["payload"]),
                timestamp=datetime.fromisoformat(r["timestamp"]),
            )
            for r in rows
        ]

    def subscribe(self, task_id: str, after_seq: int = 0) -> AsyncIterator[Event]:
        """Yield persisted events with seq > after_seq, then follow the live stream.

        The subscriber queue is registered before replaying history so events
        published concurrently are never lost; duplicates are filtered by seq.
        """
        queue: asyncio.Queue[Event] = asyncio.Queue()
        self._subscribers[task_id].append(queue)

        async def _stream() -> AsyncIterator[Event]:
            last_seq = after_seq
            try:
                for event in await self._replay(task_id, after_seq):
                    last_seq = event.seq
                    yield event
                while True:
                    event = await queue.get()
                    if event.seq > last_seq:
                        last_seq = event.seq
                        yield event
            finally:
                subscribers = self._subscribers.get(task_id, [])
                if queue in subscribers:
                    subscribers.remove(queue)
                if not subscribers:
                    self._subscribers.pop(task_id, None)

        return _stream()

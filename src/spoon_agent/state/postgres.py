"""Cluster-mode StateStore backed by Postgres (psycopg async).

Mirrors SqliteStateStore semantics with JSONB payload columns so the
orchestrator can switch backends purely via configuration.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from spoon_agent.models.domain import Artifact, PlanGraph, Task

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    goal TEXT NOT NULL,
    scenario TEXT NOT NULL,
    data JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    ticket_key TEXT
);
CREATE TABLE IF NOT EXISTS plans (
    task_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    data JSONB NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    task_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    status TEXT NOT NULL,
    depends_on JSONB NOT NULL,
    data JSONB NOT NULL,
    PRIMARY KEY (task_id, step_id)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    data JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id);
CREATE TABLE IF NOT EXISTS cancel_flags (
    task_id TEXT PRIMARY KEY,
    requested_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS hitl_requests (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    step_id TEXT,
    status TEXT NOT NULL,
    data JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hitl_task ON hitl_requests(task_id);
"""

# psycopg's execute() accepts a single statement only, so the schema is applied
# one statement at a time; every statement is IF NOT EXISTS, making init() a
# no-op on restart.
_SCHEMA_STATEMENTS = tuple(s.strip() for s in _SCHEMA.split(";") if s.strip())

# Applied after the CREATE statements so a database from before ticket_key
# gains the column before the index that names it.
_MIGRATIONS = (
    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ticket_key TEXT",
    "CREATE INDEX IF NOT EXISTS idx_tasks_ticket ON tasks(ticket_key)",
)


def init_statements() -> tuple[str, ...]:
    return _SCHEMA_STATEMENTS + _MIGRATIONS


def _decode_json(value: Any) -> Any:
    """psycopg hands back JSONB as a dict; a text column arrives as a str."""
    return value if isinstance(value, dict) else json.loads(value)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PostgresStateStore:
    """StateStore implementation for multi-instance cluster deployments."""

    def __init__(self, dsn: str, workspace_root: str | None = None) -> None:
        self._dsn = dsn
        self._conn: Any = None
        from pathlib import Path

        self._workspace_root = Path(workspace_root or "~/.spoon-agent/workspaces").expanduser()

    async def init(self) -> None:
        if self._conn is None:
            import psycopg  # noqa: PLC0415

            self._conn = await psycopg.AsyncConnection.connect(self._dsn, autocommit=True)
        for statement in init_statements():
            await self._conn.execute(statement)

    async def aclose(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> Any:
        if self._conn is None:
            raise RuntimeError("PostgresStateStore.init() must be awaited before use")
        return self._conn

    async def save_task(self, task: Task) -> None:
        if not task.workspace_dir:
            workspace = self._workspace_root / task.id
            workspace.mkdir(parents=True, exist_ok=True)
            task.workspace_dir = str(workspace)
        task.updated_at = _utcnow()
        await self.conn.execute(
            """INSERT INTO tasks (
                   id, status, goal, scenario, data, created_at, updated_at, ticket_key
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                 status = EXCLUDED.status, goal = EXCLUDED.goal, scenario = EXCLUDED.scenario,
                 data = EXCLUDED.data, updated_at = EXCLUDED.updated_at,
                 ticket_key = EXCLUDED.ticket_key""",
            (
                task.id, str(task.status), task.goal, task.scenario,
                task.model_dump_json(), task.created_at, task.updated_at, task.ticket_key,
            ),
        )

    async def get_task(self, task_id: str) -> Task | None:
        cursor = await self.conn.execute("SELECT data FROM tasks WHERE id = %s", (task_id,))
        row = await cursor.fetchone()
        return Task.model_validate(_decode_json(row[0])) if row else None

    async def list_tasks(self) -> list[Task]:
        cursor = await self.conn.execute("SELECT data FROM tasks ORDER BY created_at DESC")
        rows = await cursor.fetchall()
        return [Task.model_validate(_decode_json(r[0])) for r in rows]

    async def get_active_task_by_ticket(self, ticket_key: str) -> Task | None:
        cursor = await self.conn.execute(
            """SELECT data FROM tasks
               WHERE ticket_key = %s AND status NOT IN ('completed', 'failed', 'cancelled')
               ORDER BY updated_at DESC LIMIT 1""",
            (ticket_key,),
        )
        row = await cursor.fetchone()
        return Task.model_validate(_decode_json(row[0])) if row else None

    async def get_latest_task_by_ticket(self, ticket_key: str) -> Task | None:
        cursor = await self.conn.execute(
            """SELECT data FROM tasks WHERE ticket_key = %s
               ORDER BY updated_at DESC LIMIT 1""",
            (ticket_key,),
        )
        row = await cursor.fetchone()
        return Task.model_validate(_decode_json(row[0])) if row else None

    async def list_briefs(
        self, *, since: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["a.mime_type = %s"]
        params: list[Any] = ["application/vnd.spoon.brief+json"]
        if since:
            clauses.append("a.created_at >= %s")
            params.append(since)
        if status:
            clauses.append("t.status = %s")
            params.append(status)
        where = " AND ".join(clauses)
        cursor = await self.conn.execute(
            f"""SELECT a.data, t.status
                FROM artifacts a JOIN tasks t ON t.id = a.task_id
                WHERE {where}
                ORDER BY a.created_at DESC""",
            params,
        )
        rows = await cursor.fetchall()
        return [{"status": row[1], "artifact": _decode_json(row[0])} for row in rows]

    async def save_plan(self, plan: PlanGraph) -> None:
        # One transaction: the connection is autocommit, so without it a failure
        # between the plan row and the step rows would leave half a plan behind.
        async with self.conn.transaction():
            await self.conn.execute(
                """INSERT INTO plans (task_id, version, data) VALUES (%s, %s, %s)
                   ON CONFLICT (task_id) DO UPDATE SET
                     version = EXCLUDED.version, data = EXCLUDED.data""",
                (plan.task_id, plan.version, plan.model_dump_json()),
            )
            for step in plan.steps:
                await self.conn.execute(
                    """INSERT INTO steps (task_id, step_id, status, depends_on, data)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (task_id, step_id) DO UPDATE SET
                         status = EXCLUDED.status, depends_on = EXCLUDED.depends_on,
                         data = EXCLUDED.data""",
                    (
                        plan.task_id, step.id, str(step.status),
                        json.dumps(step.depends_on), step.model_dump_json(),
                    ),
                )
            # A replan drops the failed step and any pending step it replaced;
            # their rows must go too, or the table keeps nodes no plan has.
            await self.conn.execute(
                "DELETE FROM steps WHERE task_id = %s AND step_id <> ALL(%s)",
                (plan.task_id, [step.id for step in plan.steps]),
            )

    async def get_plan(self, task_id: str) -> PlanGraph | None:
        cursor = await self.conn.execute("SELECT data FROM plans WHERE task_id = %s", (task_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        return PlanGraph.model_validate(_decode_json(row[0]))

    async def save_artifact(self, artifact: Artifact) -> None:
        await self.conn.execute(
            """INSERT INTO artifacts (id, task_id, step_id, name, path, mime_type, data, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                 name = EXCLUDED.name, path = EXCLUDED.path,
                 mime_type = EXCLUDED.mime_type, data = EXCLUDED.data""",
            (
                artifact.id, artifact.task_id, artifact.step_id, artifact.name,
                artifact.path, artifact.mime_type, artifact.model_dump_json(),
                artifact.created_at,
            ),
        )

    async def get_artifact(self, artifact_id: str) -> Artifact | None:
        cursor = await self.conn.execute("SELECT data FROM artifacts WHERE id = %s", (artifact_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        return Artifact.model_validate(_decode_json(row[0]))

    async def list_artifacts(self, task_id: str) -> list[Artifact]:
        cursor = await self.conn.execute(
            "SELECT data FROM artifacts WHERE task_id = %s ORDER BY created_at", (task_id,)
        )
        rows = await cursor.fetchall()
        return [Artifact.model_validate(_decode_json(r[0])) for r in rows]

    async def request_cancel(self, task_id: str) -> None:
        await self.conn.execute(
            """INSERT INTO cancel_flags (task_id, requested_at) VALUES (%s, %s)
               ON CONFLICT (task_id) DO NOTHING""",
            (task_id, _utcnow()),
        )

    async def is_cancelled(self, task_id: str) -> bool:
        cursor = await self.conn.execute(
            "SELECT 1 FROM cancel_flags WHERE task_id = %s", (task_id,)
        )
        return await cursor.fetchone() is not None

    async def clear_cancel(self, task_id: str) -> None:
        await self.conn.execute("DELETE FROM cancel_flags WHERE task_id = %s", (task_id,))

    async def save_hitl_request(
        self, request_id: str, task_id: str, step_id: str | None, data: dict[str, Any]
    ) -> None:
        await self.conn.execute(
            """INSERT INTO hitl_requests (id, task_id, step_id, status, data, created_at)
               VALUES (%s, %s, %s, 'pending', %s, %s)
               ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, data = EXCLUDED.data""",
            (request_id, task_id, step_id, json.dumps(data), _utcnow()),
        )

    async def get_hitl_request(self, request_id: str) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            "SELECT id, task_id, step_id, status, data FROM hitl_requests WHERE id = %s",
            (request_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "id": row[0], "task_id": row[1], "step_id": row[2], "status": row[3],
            "data": _decode_json(row[4]),
        }

    async def resolve_hitl_request(
        self, request_id: str, status: str, decision: dict[str, Any] | None = None
    ) -> None:
        if decision is None:
            await self.conn.execute(
                "UPDATE hitl_requests SET status = %s WHERE id = %s", (status, request_id)
            )
            return
        # The decision is stored with the request so a worker waiting in another
        # process can read back what was approved.
        cursor = await self.conn.execute(
            "SELECT data FROM hitl_requests WHERE id = %s", (request_id,)
        )
        row = await cursor.fetchone()
        data = row[0] if row is not None and isinstance(row[0], dict) else {}
        data["decision"] = decision
        await self.conn.execute(
            "UPDATE hitl_requests SET status = %s, data = %s WHERE id = %s",
            (status, json.dumps(data), request_id),
        )

    async def count_pending_hitl(self, task_id: str) -> int:
        cursor = await self.conn.execute(
            "SELECT COUNT(*) FROM hitl_requests WHERE task_id = %s AND status = 'pending'",
            (task_id,),
        )
        row = await cursor.fetchone()
        return int(row[0]) if row is not None else 0

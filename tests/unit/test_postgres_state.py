"""Unit tests for PostgresStateStore: schema bootstrap and save_plan atomicity.

psycopg's `execute` accepts one statement per call, so a fake connection here
rejects multi-statement SQL exactly like the driver does: a regression that
hands it the whole schema fails in this suite instead of at cluster startup.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from spoon_agent.models.domain import PlanGraph, Step, StepStatus, Task
from spoon_agent.state.postgres import _SCHEMA_STATEMENTS, PostgresStateStore, init_statements


class FakeCursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    async def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    async def fetchall(self) -> list[Any]:
        return self._rows


class FakeTransaction:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn

    async def __aenter__(self) -> FakeTransaction:
        self._conn.calls.append("BEGIN")
        return self

    async def __aexit__(self, exc_type: Any, *_: Any) -> bool:
        self._conn.calls.append("ROLLBACK" if exc_type else "COMMIT")
        return False


class FakeConnection:
    """Mimics psycopg.AsyncConnection: single statements, explicit transactions."""

    def __init__(self, *, fail_on: str | None = None) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.calls: list[str] = []
        self.closed = False
        self._fail_on = fail_on

    async def execute(self, sql: str, params: Any = None) -> FakeCursor:
        if ";" in sql.strip():
            raise RuntimeError("cannot insert multiple commands into a prepared statement")
        if self._fail_on is not None and self._fail_on in sql:
            raise RuntimeError(f"boom on {self._fail_on}")
        self.executed.append((" ".join(sql.split()), params))
        return FakeCursor([])

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)

    async def close(self) -> None:
        self.closed = True


def _install_psycopg(monkeypatch: pytest.MonkeyPatch, conn: FakeConnection) -> list[dict[str, Any]]:
    connects: list[dict[str, Any]] = []

    class AsyncConnection:
        @staticmethod
        async def connect(dsn: str, **kwargs: Any) -> FakeConnection:
            connects.append({"dsn": dsn, **kwargs})
            return conn

    monkeypatch.setitem(sys.modules, "psycopg", type(sys)("psycopg"))
    sys.modules["psycopg"].AsyncConnection = AsyncConnection  # type: ignore[attr-defined]
    return connects


async def test_init_applies_each_schema_statement_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection()
    connects = _install_psycopg(monkeypatch, conn)
    store = PostgresStateStore("postgres://test/db")

    await store.init()

    assert connects == [{"dsn": "postgres://test/db", "autocommit": True}]
    assert len(conn.executed) == len(init_statements())
    created = conn.executed[: len(_SCHEMA_STATEMENTS)]
    assert all(sql.startswith("CREATE") for sql, _ in created)
    assert conn.executed[len(_SCHEMA_STATEMENTS)][0].startswith("ALTER TABLE")


def test_schema_statements_are_single_create_statements() -> None:
    assert _SCHEMA_STATEMENTS, "schema must not be empty"
    for statement in _SCHEMA_STATEMENTS:
        assert ";" not in statement
        assert statement.startswith(("CREATE TABLE", "CREATE INDEX"))
        assert "IF NOT EXISTS" in statement


async def test_init_reapplies_the_schema_without_reconnecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection()
    connects = _install_psycopg(monkeypatch, conn)
    store = PostgresStateStore("postgres://test/db")

    await store.init()
    await store.init()

    assert len(connects) == 1
    assert len(conn.executed) == 2 * len(init_statements())


async def test_save_plan_writes_plan_and_steps_in_one_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection()
    _install_psycopg(monkeypatch, conn)
    store = PostgresStateStore("postgres://test/db")
    await store.init()
    conn.executed.clear()
    conn.calls.clear()

    plan = PlanGraph(
        task_id="t1",
        steps=[Step(id="a", title="a", goal="ga"), Step(id="b", title="b", goal="gb")],
    )
    await store.save_plan(plan)

    assert conn.calls == ["BEGIN", "COMMIT"]
    assert [sql.split()[2] for sql, _ in conn.executed] == ["plans", "steps", "steps", "steps"]
    assert all("ON CONFLICT" in sql for sql, _ in conn.executed[:3])
    assert conn.executed[1][1][1] == "a"
    assert conn.executed[2][1][1] == "b"
    # Steps dropped by a replan are deleted in the same transaction.
    delete_sql, delete_params = conn.executed[3]
    assert delete_sql.startswith("DELETE FROM steps")
    assert delete_params == ("t1", ["a", "b"])


async def test_save_plan_rolls_back_when_a_step_write_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection(fail_on="INSERT INTO steps")
    _install_psycopg(monkeypatch, conn)
    store = PostgresStateStore("postgres://test/db")
    await store.init()
    conn.calls.clear()

    plan = PlanGraph(task_id="t1", steps=[Step(id="a", title="a", goal="ga")])
    with pytest.raises(RuntimeError, match="boom"):
        await store.save_plan(plan)

    assert conn.calls == ["BEGIN", "ROLLBACK"]


@pytest.mark.skipif(not os.environ.get("SPOON_POSTGRES_DSN"), reason="needs a real Postgres")
async def test_roundtrip_against_a_real_postgres(tmp_path: Path) -> None:
    pytest.importorskip("psycopg")
    store = PostgresStateStore(os.environ["SPOON_POSTGRES_DSN"], str(tmp_path))
    await store.init()
    try:
        await store.init()  # restart must stay a no-op
        task = Task(goal="roundtrip", scenario="code_engineering")
        await store.save_task(task)
        loaded = await store.get_task(task.id)
        assert loaded is not None and loaded.goal == "roundtrip"

        plan = PlanGraph(task_id=task.id, steps=[Step(id="s1", title="t", goal="g")])
        await store.save_plan(plan)
        fetched = await store.get_plan(task.id)
        assert fetched is not None and [s.id for s in fetched.steps] == ["s1"]

        await store.save_plan(
            PlanGraph(
                task_id=task.id,
                steps=[
                    Step(id="s1", title="t", goal="g", status=StepStatus.COMPLETED),
                    Step(id="bad", title="b", goal="g", status=StepStatus.FAILED),
                ],
            )
        )
        await store.save_plan(
            PlanGraph(
                task_id=task.id,
                version=2,
                replans_used=1,
                steps=[
                    Step(id="s1", title="t", goal="g", status=StepStatus.COMPLETED),
                    Step(id="fix", title="f", goal="g"),
                ],
            )
        )
        cursor = await store.conn.execute(
            "SELECT step_id FROM steps WHERE task_id = %s", (task.id,)
        )
        rows = await cursor.fetchall()
        ids = sorted(r["step_id"] if isinstance(r, dict) else r[0] for r in rows)
        assert ids == ["fix", "s1"]
    finally:
        await store.aclose()

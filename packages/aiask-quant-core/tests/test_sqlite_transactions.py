"""Exercise transaction failures and overlapping users of the same async SQLite handle."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
import sqlite3
import threading

import pytest

from aiask_quant_core.storage import SQLiteAdapter
from aiask_quant_core.storage.sqlite.schema_base import SQLiteConnection


@asynccontextmanager
async def database(tmp_path):
    db = SQLiteAdapter(tmp_path / "atomic.sqlite3")
    try:
        async with db.acquire() as conn:
            await conn.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")
            await conn.execute(
                "CREATE TABLE child(parent_id INTEGER REFERENCES sample(id) DEFERRABLE INITIALLY DEFERRED)"
            )
            yield db, conn
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["transaction", "execute", "executemany", "fetch", "native", "adapter"])
async def test_rejected_commit_discards_all_writes_and_releases_handle(tmp_path, entry):
    async with database(tmp_path) as (db, conn):
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            if entry == "transaction":
                async with conn.transaction():
                    await db.paper_ledger.save_paper_account({"id": "rejected"})
                    async with conn.transaction():
                        await conn.execute("INSERT INTO child VALUES (7)")
            elif entry == "execute":
                await conn.execute("INSERT INTO child VALUES (7)")
            elif entry == "executemany":
                await conn.executemany("INSERT INTO child VALUES ($1)", [(7,), (8,)])
            elif entry == "fetch":
                await conn.fetch("INSERT INTO child VALUES (7) RETURNING parent_id")
            elif entry == "native":
                await db.fetch("INSERT INTO child VALUES (?) RETURNING parent_id", 7)
            else:
                await db.execute("INSERT INTO child VALUES (?)", 7)
        assert not db.connection.in_transaction
        async with conn.transaction():
            await conn.execute("INSERT INTO sample VALUES (7)")
        with closing(sqlite3.connect(db.path)) as reader:
            assert reader.execute("SELECT * FROM sample").fetchall() == [(7,)]
            assert reader.execute("SELECT * FROM child").fetchall() == []
            assert reader.execute("SELECT * FROM paper_accounts WHERE id='rejected'").fetchall() == []


@pytest.mark.asyncio
async def test_failed_implicit_batch_never_leaks_into_later_work(tmp_path):
    async with database(tmp_path) as (_, conn):
        with pytest.raises(sqlite3.IntegrityError):
            await conn.executemany("INSERT INTO sample VALUES ($1)", [(1,), (1,)])
        await conn.execute("INSERT INTO sample VALUES (2)")
        assert await conn.fetch("SELECT * FROM sample ORDER BY id") == [{"id": 2}]


@pytest.mark.asyncio
async def test_unrelated_tasks_cannot_join_or_read_a_transaction(tmp_path):
    async with database(tmp_path) as (db, conn):
        async def unrelated_transaction():
            async with conn.transaction():
                await conn.execute("INSERT INTO sample VALUES (2)")

        async def borrow():
            async with db.acquire():
                pass

        with pytest.raises(ValueError, match="abort"):
            async with conn.transaction():
                await conn.execute("INSERT INTO sample VALUES (1)")
                # The owner waits for the other tasks, so a lock held across the
                # transaction would deadlock and cannot be used for isolation.
                async with asyncio.timeout(2):
                    results = await asyncio.gather(
                        unrelated_transaction(),
                        borrow(),
                        conn.execute("INSERT INTO sample VALUES (3)"),
                        conn.executemany("INSERT INTO sample VALUES ($1)", [(4,)]),
                        conn.fetchrow("SELECT * FROM sample"),
                        conn.execute_migration("CREATE TABLE unrelated(value)"),
                        conn.ensure_schema_object("VIEW", "unrelated_view", "CREATE VIEW unrelated_view AS SELECT * FROM sample"),
                        db.fetchval("SELECT id FROM sample WHERE id = ?", 1),
                        db.execute("INSERT INTO sample VALUES (?)", 5),
                        db.paper_ledger.save_paper_account({"id": "unrelated"}),
                        return_exceptions=True,
                    )
                for result in results:
                    assert isinstance(result, RuntimeError) and "another task" in str(result), result
                assert await conn.fetch("SELECT * FROM sample") == [{"id": 1}]
                raise ValueError("abort")
        assert await conn.fetch("SELECT * FROM sample") == []
        await asyncio.create_task(unrelated_transaction())
        assert await conn.fetch("SELECT * FROM sample") == [{"id": 2}]


@pytest.mark.asyncio
async def test_cancelling_a_nested_owner_releases_connection(tmp_path):
    async with database(tmp_path) as (_, conn):
        started = asyncio.Event()

        async def write_and_wait():
            async with conn.transaction():
                await conn.execute("INSERT INTO sample VALUES (1)")
                async with conn.transaction():
                    await conn.execute("INSERT INTO sample VALUES (2)")
                    started.set()
                    await asyncio.Future()

        task = asyncio.create_task(write_and_wait())
        async with asyncio.timeout(2):
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        async with conn.transaction():
            await conn.execute("INSERT INTO sample VALUES (3)")
        assert await conn.fetch("SELECT * FROM sample") == [{"id": 3}]


@pytest.mark.asyncio
async def test_sqlite_automatic_rollback_cannot_start_untracked_work():
    with closing(sqlite3.connect(":memory:")) as raw:
        raw.row_factory = sqlite3.Row
        conn = SQLiteConnection(raw, threading.RLock())
        await conn.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY)")
        with pytest.raises(RuntimeError, match="aborted"):
            async with conn.transaction():
                await conn.execute("INSERT INTO sample VALUES (1)")
                with pytest.raises(sqlite3.IntegrityError):
                    async with conn.transaction():
                        await conn.execute("INSERT OR ROLLBACK INTO sample VALUES (1)")
                await conn.execute("INSERT INTO sample VALUES (2)")
        async with conn.transaction():
            await conn.execute("INSERT INTO sample VALUES (3)")
        assert await conn.fetch("SELECT * FROM sample") == [{"id": 3}]


@pytest.mark.asyncio
async def test_close_cannot_commit_another_tasks_changes(tmp_path):
    async with database(tmp_path) as (db, conn):
        with pytest.raises(ValueError, match="abort"):
            async with conn.transaction():
                await conn.execute("INSERT INTO sample VALUES (1)")
                with pytest.raises(RuntimeError, match="transaction"):
                    await asyncio.create_task(db.close())
                raise ValueError("abort")
        assert await conn.fetch("SELECT * FROM sample") == []


@pytest.mark.asyncio
async def test_rejected_close_preserves_the_registered_adapter(tmp_path, monkeypatch):
    from aiask_quant_core.storage import close_db, get_db

    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("AIASK_SQLITE_PATH", "registered.sqlite3")
    monkeypatch.delenv("AKSHARE_MCP_SQLITE_PATH", raising=False)
    db = get_db()
    try:
        async with db.acquire() as conn, conn.transaction():
            with pytest.raises(RuntimeError, match="transaction"):
                await asyncio.create_task(close_db())
            assert get_db() is db
            await db.paper_ledger.save_paper_account({"id": "unchanged"})
        assert (await db.get_paper_account("unchanged"))["id"] == "unchanged"
    finally:
        await close_db()
        await db.close()


@pytest.mark.asyncio
async def test_rollback_failure_invalidates_connection_instead_of_committing_changes():
    class FailedRollback(sqlite3.Connection):
        def rollback(self):
            raise sqlite3.OperationalError("rollback failed")

    with closing(sqlite3.connect(":memory:", factory=FailedRollback)) as raw:
        conn = SQLiteConnection(raw, threading.RLock())
        await conn.execute("CREATE TABLE sample(id INTEGER)")
        with pytest.raises(sqlite3.OperationalError, match="rollback failed"):
            async with conn.transaction():
                await conn.execute("INSERT INTO sample VALUES (1)")
                raise ValueError("abort")
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            raw.execute("SELECT * FROM sample")


@pytest.mark.asyncio
async def test_closing_idle_adapter_still_flushes_legacy_raw_writes(tmp_path):
    async with database(tmp_path) as (db, _):
        db.connection.execute("INSERT INTO sample VALUES (8)")
    with closing(sqlite3.connect(db.path)) as reader:
        assert reader.execute("SELECT id FROM sample").fetchall() == [(8,)]

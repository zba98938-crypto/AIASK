"""Exercise real shipped versions, including databases with misleading ledger entries."""
from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import sqlite3
import threading

import pytest

from aiask_quant_core.storage.sqlite import SQLiteAdapter, schema_app_core as migrations
from aiask_quant_core.storage.sqlite.schema_base import SQLiteConnection


@pytest.mark.asyncio
async def test_failed_initialization_never_publishes_a_ready_adapter(tmp_path):
    path = tmp_path / "partial.sqlite"
    adapter = SQLiteAdapter(path=path)
    await adapter.initialize()
    await adapter.close()
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("UPDATE mcp_schema_migrations SET checksum='obsolete' WHERE namespace='app_core'")
    for _ in range(2):
        with pytest.raises(migrations.SchemaMigrationDrift):
            await adapter.initialize()
        assert adapter.connection is None
        assert not adapter._initialized
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT DISTINCT checksum FROM mcp_schema_migrations WHERE namespace='app_core'").fetchall() == [("obsolete",)]


@pytest.mark.asyncio
async def test_same_checksum_missing_object_rejected_without_repair(tmp_path):
    path = tmp_path / "refreshed.sqlite"
    adapter = SQLiteAdapter(path=path)
    await adapter.initialize()
    await adapter.close()
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DROP INDEX idx_app_sessions_user_id")
        before = raw.execute("SELECT * FROM mcp_schema_migrations").fetchall()
    with pytest.raises(migrations.SchemaMigrationDrift, match="idx_app_sessions_user_id"):
        await adapter.initialize()
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT * FROM mcp_schema_migrations").fetchall() == before
        assert raw.execute("SELECT sql FROM sqlite_schema WHERE name='idx_app_sessions_user_id'").fetchone() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("versions", [1, 2, 3, 4, 5])
async def test_each_historical_prefix_upgrades_once_and_preserves_rows(tmp_path, versions):
    from aiask_quant_core.storage.sqlite.schema_audit import audit_database

    path = tmp_path / "历史 #.sqlite"
    with closing(sqlite3.connect(path)) as raw:
        raw.row_factory = sqlite3.Row
        conn = SQLiteConnection(raw, threading.RLock())
        await migrations.ensure_schema_migration_table(conn)
        files = sorted(migrations._APP_CORE_MIGRATIONS_DIR.glob("*.sql"))
        assert len(files) == 5
        for file in files[:versions]:
            sql = file.read_text(encoding="utf-8")
            await conn.execute(sql)
            await conn.execute(
                "INSERT INTO mcp_schema_migrations(namespace, migration_key, checksum, source_module) VALUES ('app_core',$1,$2,$3)",
                file.stem, hashlib.sha256(sql.encode()).hexdigest(), "historical-owner",
            )
        await conn.execute("INSERT INTO app_users(id,username,password_hash) VALUES('fixture','preserved','test-only')")
    adapter = SQLiteAdapter(path=path)
    for _ in range(2):
        await adapter.initialize()
        assert await adapter.fetchval("SELECT username FROM app_users WHERE id='fixture'") == "preserved"
        assert await adapter.fetchval("SELECT COUNT(*) FROM mcp_schema_migrations WHERE namespace='app_core'") == 5
        assert await adapter.fetchval("SELECT COUNT(*) FROM mcp_schema_migrations WHERE source_module='historical-owner'") == versions
        await adapter.close()
    result = audit_database(path)
    assert result["ok"], result["blocking_reasons"]
    assert len(result["applied_versions"]) == 5


@pytest.mark.asyncio
async def test_active_initialization_waits_for_schema_owner(tmp_path, monkeypatch):
    adapter = SQLiteAdapter(path=tmp_path / "race.sqlite")
    original = adapter._init_tables
    entered, resume = asyncio.Event(), asyncio.Event()

    async def wait():
        entered.set()
        await resume.wait()
        await original()

    monkeypatch.setattr(adapter, "_init_tables", wait)
    creator = asyncio.create_task(adapter.initialize())
    await entered.wait()
    reader = asyncio.create_task(adapter.fetchval("SELECT 1"))
    await asyncio.sleep(0)
    visible = reader.done()
    resume.set()
    await creator
    assert await reader == 1
    await adapter.close()
    assert not visible


@pytest.mark.asyncio
async def test_drift_detected_before_an_earlier_gap_can_be_backfilled(tmp_path):
    adapter = SQLiteAdapter(path=tmp_path / "gap.sqlite")
    await adapter.initialize()
    await adapter.close()
    with closing(sqlite3.connect(adapter.path)) as raw, raw:
        raw.execute("DELETE FROM mcp_schema_migrations WHERE migration_key='002_user_preferences'")
        raw.execute("UPDATE mcp_schema_migrations SET checksum='changed' WHERE migration_key='004_session_mfa_verified'")
    with pytest.raises(migrations.SchemaMigrationDrift):
        await adapter.initialize()
    with closing(sqlite3.connect(adapter.path)) as raw:
        assert raw.execute("SELECT COUNT(*) FROM mcp_schema_migrations WHERE namespace='app_core'").fetchone()[0] == 4


@pytest.mark.asyncio
async def test_checkpoint_cannot_modify_an_app_migration(tmp_path):
    adapter = SQLiteAdapter(path=tmp_path / "reserved.sqlite")
    await adapter.initialize()
    try:
        async with adapter.acquire() as conn:
            before = await conn.fetch("SELECT * FROM mcp_schema_migrations WHERE namespace='app_core'")
            with pytest.raises(ValueError, match="app_core"):
                await migrations.record_schema_namespace_checkpoint(
                    conn, namespace="app_core", migration_key=before[0]["migration_key"], source_module="new",
                )
            assert await conn.fetch("SELECT * FROM mcp_schema_migrations WHERE namespace='app_core'") == before
    finally:
        await adapter.close()


@pytest.mark.asyncio
async def test_existing_damaged_ledger_is_never_repaired_before_rejection(tmp_path):
    adapter = SQLiteAdapter(path=tmp_path / "absent-index.sqlite")
    await adapter.initialize()
    await adapter.close()
    with closing(sqlite3.connect(adapter.path)) as raw, raw:
        raw.execute("DROP INDEX idx_mcp_schema_migrations_namespace_applied")
        raw.execute("UPDATE mcp_schema_migrations SET checksum='changed' WHERE namespace='app_core'")
        before = raw.execute("SELECT * FROM mcp_schema_migrations").fetchall()
    with pytest.raises(migrations.SchemaMigrationDrift):
        await adapter.initialize()
    with closing(sqlite3.connect(adapter.path)) as raw:
        assert raw.execute("SELECT * FROM mcp_schema_migrations").fetchall() == before
        assert raw.execute("SELECT 1 FROM sqlite_schema WHERE name='idx_mcp_schema_migrations_namespace_applied'").fetchone() is None


@pytest.mark.asyncio
async def test_unversioned_objects_are_not_assumed_to_have_applied_migrations(tmp_path):
    adapter = SQLiteAdapter(path=tmp_path / "ownerless.sqlite")
    with closing(sqlite3.connect(adapter.path)) as raw:
        raw.execute("CREATE TABLE app_users(id TEXT PRIMARY KEY)")
    with pytest.raises(migrations.SchemaMigrationDrift, match="app_users"):
        await adapter.initialize()
    with closing(sqlite3.connect(adapter.path)) as raw:
        assert raw.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall() == [("app_users",)]


@pytest.mark.asyncio
async def test_non_text_migration_keys_are_reported_as_invalid(tmp_path):
    from aiask_quant_core.storage.sqlite.schema_audit import audit_database

    adapter = SQLiteAdapter(path=tmp_path / "invalid-key.sqlite")
    await adapter.initialize()
    await adapter.close()
    with closing(sqlite3.connect(adapter.path)) as raw, raw:
        raw.execute("UPDATE mcp_schema_migrations SET migration_key=? WHERE migration_key='004_session_mfa_verified'", (b"bad",))
    assert "invalid_migration_key" in audit_database(adapter.path)["blocking_reasons"]
    with pytest.raises(migrations.SchemaMigrationDrift):
        await adapter.initialize()


@pytest.mark.asyncio
@pytest.mark.parametrize("table", ["MCP_SCHEMA_MIGRATIONS", "APP_USERS"])
async def test_noncanonical_sqlite_name_never_tricks_new_database_check(tmp_path, table):
    adapter = SQLiteAdapter(path=tmp_path / "case.sqlite")
    with closing(sqlite3.connect(adapter.path)) as raw, raw:
        if table == "MCP_SCHEMA_MIGRATIONS":
            raw.execute("""CREATE TABLE MCP_SCHEMA_MIGRATIONS(
                namespace TEXT, migration_key TEXT, checksum TEXT, source_module TEXT,
                applied_at TEXT, UNIQUE(namespace, migration_key))""")
            raw.execute("INSERT INTO MCP_SCHEMA_MIGRATIONS VALUES('app_core','005_frontend_behavior_events','stale','old','2020')")
        else:
            raw.execute("CREATE TABLE APP_USERS(id TEXT PRIMARY KEY)")
    with pytest.raises(migrations.SchemaMigrationDrift):
        await adapter.initialize()
    with closing(sqlite3.connect(adapter.path)) as raw:
        assert raw.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall() == [(table,)]
        if table == "MCP_SCHEMA_MIGRATIONS":
            assert raw.execute("SELECT checksum FROM MCP_SCHEMA_MIGRATIONS").fetchall() == [("stale",)]


@pytest.mark.asyncio
async def test_unrelated_trigger_names_do_not_collide_with_table_names(tmp_path):
    adapter = SQLiteAdapter(path=tmp_path / "trigger.sqlite")
    with closing(sqlite3.connect(adapter.path)) as raw:
        raw.executescript("""
            CREATE TABLE unrelated(id INTEGER);
            CREATE TRIGGER app_users AFTER INSERT ON unrelated BEGIN SELECT 1; END;
            CREATE TRIGGER mcp_schema_migrations AFTER DELETE ON unrelated BEGIN SELECT 2; END;
        """)
    try:
        await adapter.initialize()
        assert await adapter.fetchval("SELECT COUNT(*) FROM mcp_schema_migrations WHERE namespace='app_core'") == 5
        assert await adapter.fetchval("SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger' AND tbl_name='unrelated'") == 2
    finally:
        await adapter.close()

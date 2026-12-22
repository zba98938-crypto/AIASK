"""Applied SQL identity is immutable, including when the old ledger was changed."""
import hashlib
import sqlite3
import threading

import pytest

from aiask_quant_core.storage.sqlite.schema_base import SQLiteConnection
from aiask_quant_core.storage.sqlite import schema_app_core as migrations


def connection(tmp_path):
    raw = sqlite3.connect(tmp_path / "migrations.sqlite3")
    raw.row_factory = sqlite3.Row
    return raw, SQLiteConnection(raw, threading.RLock())


@pytest.mark.asyncio
async def test_changed_applied_sql_is_refused_without_rewriting_history(tmp_path, monkeypatch):
    directory = tmp_path / "sql"
    directory.mkdir()
    script = directory / "001_sample.sql"
    original = "CREATE TABLE sample(id INTEGER PRIMARY KEY);"
    script.write_text(original)
    monkeypatch.setattr(migrations, "_APP_CORE_MIGRATIONS_DIR", directory)
    raw, conn = connection(tmp_path)
    try:
        await migrations.run_app_core_migrations(conn)
        before = await conn.fetchrow("SELECT * FROM mcp_schema_migrations")
        script.write_text("CREATE TABLE sample(id INTEGER PRIMARY KEY, extra TEXT);")
        with pytest.raises(migrations.SchemaMigrationDrift, match="001_sample"):
            await migrations.run_app_core_migrations(conn)
        assert await conn.fetchrow("SELECT * FROM mcp_schema_migrations") == before
        assert [row["name"] for row in await conn.fetch("PRAGMA table_info(sample)")] == ["id"]
        assert before["checksum"] == hashlib.sha256(original.encode()).hexdigest()
    finally:
        raw.close()


@pytest.mark.asyncio
async def test_same_sql_is_idempotent_and_a_failed_version_rolls_back(tmp_path, monkeypatch):
    directory = tmp_path / "sql"
    directory.mkdir()
    (directory / "001_sample.sql").write_text("CREATE TABLE sample(id INTEGER PRIMARY KEY);")
    monkeypatch.setattr(migrations, "_APP_CORE_MIGRATIONS_DIR", directory)
    raw, conn = connection(tmp_path)
    try:
        await migrations.run_app_core_migrations(conn)
        await conn.execute("INSERT INTO sample VALUES(7)")
        await migrations.run_app_core_migrations(conn)
        assert await conn.fetchval("SELECT COUNT(*) FROM mcp_schema_migrations") == 1
        (directory / "002_broken.sql").write_text(
            "CREATE TABLE half_applied(id INTEGER); INSERT INTO absent VALUES(1);"
        )
        with pytest.raises(sqlite3.OperationalError):
            await migrations.run_app_core_migrations(conn)
        assert await conn.fetchval("SELECT COUNT(*) FROM sqlite_master WHERE name='half_applied'") == 0
        assert await conn.fetchval("SELECT COUNT(*) FROM mcp_schema_migrations") == 1
        assert await conn.fetchval("SELECT id FROM sample") == 7
    finally:
        raw.close()

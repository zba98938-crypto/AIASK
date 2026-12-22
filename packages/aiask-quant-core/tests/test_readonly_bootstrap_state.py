"""A read-only service can check bootstrap requirements without opening SQLite."""

import pytest

from aiask_quant_core.storage.sqlite import SQLiteAdapter


@pytest.mark.asyncio
async def test_bootstrap_requirement_tracks_open_close_and_read_only_mode(tmp_path):
    path = tmp_path / "host.db"
    writer = SQLiteAdapter(path)
    reader = SQLiteAdapter(path, read_only=True)
    assert writer.requires_writable_bootstrap
    assert not reader.requires_writable_bootstrap
    assert writer.connection is reader.connection is None
    assert not path.exists()
    try:
        await writer.initialize()
        assert not writer.requires_writable_bootstrap
        await reader.initialize()
        assert not reader.requires_writable_bootstrap
        assert reader.connection.execute("PRAGMA query_only").fetchone()[0] == 1
    finally:
        await reader.close()
        await writer.close()
    assert writer.requires_writable_bootstrap
    assert not reader.requires_writable_bootstrap


@pytest.mark.asyncio
async def test_initialized_memory_database_allows_non_mutating_reads():
    db = SQLiteAdapter(":memory:")
    try:
        await db.initialize()
        assert not db.requires_writable_bootstrap
        before = db.connection.total_changes
        async with db.acquire() as conn:
            assert await conn.fetchval("SELECT 1") == 1
        assert db.connection.total_changes == before
    finally:
        await db.close()

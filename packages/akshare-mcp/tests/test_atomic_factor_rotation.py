from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from aiask_quant_core.storage.sqlite import SQLiteAdapter
from akshare_mcp.services.factor_mining_factory.pool import storage


@pytest.mark.asyncio
@pytest.mark.parametrize('adapter', [True, False])
async def test_rotation_success_and_version_conflict(tmp_path, adapter):
    path = tmp_path / 'rotation.db'
    db = SQLiteAdapter(path=path) if adapter else SimpleNamespace(conn=sqlite3.connect(path))
    if adapter:
        await db.initialize()
    try:
        assert await storage.ensure_factor_pool_tables(db)
        old = dict(factor_id='a', name='a', family='momentum', expression_dsl='rank(close)',
                   status='active', admission_date='2026-01-05')
        new = dict(old, factor_id='b', name='b')
        await storage.rotate_pool(db, [old])
        current, = await storage.load_active_pool_from_db(db)
        with pytest.raises(RuntimeError, match='version_conflict'):
            await storage.rotate_pool(db, [new, dict(current, status='retired', updated_at='stale')])
        assert await storage.load_active_pool_from_db(db) == [current]
        await storage.rotate_pool(db, [new, dict(current, status='retired')])
        with closing(sqlite3.connect(path)) as con:
            assert con.execute('SELECT factor_id,status FROM factor_pool_active ORDER BY factor_id').fetchall() == [
                ('a','retired'), ('b','active')]
    finally:
        if adapter:
            await db.close()
        else:
            db.conn.close()

from __future__ import annotations

from contextlib import closing
import json
import sqlite3

import pytest

from aiask_quant_core.storage.sqlite import SQLiteAdapter


@pytest.mark.asyncio
async def test_read_only_audit_checks_objects_independently_of_checkpoint_ownership(tmp_path, capsys):
    from strategy_factory.cli.audit_schema import main

    db = tmp_path / "empty ?#.sqlite"
    args = ["--db", str(db)]

    def audit(code):
        assert main(args) == code
        return json.loads(capsys.readouterr().out)

    assert "database_missing" in audit(1)["blocking_reasons"]
    assert not db.exists()
    with closing(sqlite3.connect(db)) as raw:
        raw.execute("CREATE TABLE untouched(id INTEGER)")
    before = db.read_bytes()
    assert "migration_ledger_missing" in audit(1)["blocking_reasons"]
    assert db.read_bytes() == before

    adapter = SQLiteAdapter(path=db)
    await adapter.initialize()
    await adapter.close()
    report = audit(0)
    assert set(report["owners"]) == {"app_core", "market", "factory", "vector"}
    assert all(report["owners"][name]["count"] > 0 for name in report["owners"])
    with closing(sqlite3.connect(db)) as raw, raw:
        raw.execute("UPDATE mcp_schema_migrations SET source_module='renamed' WHERE namespace='strategy_runtime'")
        raw.execute("CREATE TABLE extra_evidence(id INTEGER)")
    assert audit(0)["owners"] == report["owners"]

    with closing(sqlite3.connect(db)) as raw, raw:
        raw.execute("DROP INDEX idx_mcp_schema_migrations_namespace_applied")
        raw.execute("DROP TRIGGER market_doc_chunks_fts_au")
        raw.execute("DROP INDEX idx_strategy_signals_date")
        raw.execute("CREATE INDEX idx_strategy_signals_date ON strategy_signals(code)")
        raw.execute("DROP TABLE kline_1d")
        raw.execute("ALTER TABLE app_sessions DROP COLUMN mfa_verified_at")
    before = db.read_bytes()
    reasons = audit(1)["blocking_reasons"]
    assert "missing:app_core:index:idx_mcp_schema_migrations_namespace_applied" in reasons
    assert "missing:vector:trigger:market_doc_chunks_fts_au" in reasons
    assert "changed:factory:index:idx_strategy_signals_date" in reasons
    assert "missing:market:table:kline_1d" in reasons
    assert "changed:app_core:table:app_sessions" in reasons
    assert db.read_bytes() == before

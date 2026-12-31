"""Exercise only synthetic SQLite databases under pytest's private directory."""

import json
import sqlite3
from contextlib import closing

import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.infrastructure.factory_schema import verify_factory_schema

INDEX = "idx_strategy_factory_run_artifacts_type"


@pytest.fixture
def source(tmp_path):
    import asyncio

    path = tmp_path / "old ?#.db"

    async def seed():
        adapter = SQLiteAdapter(path=path)
        await adapter.initialize()
        await adapter.close()

    asyncio.run(seed())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO paper_accounts(id,name,initial_capital,current_capital,total_value) VALUES ('a','demo',100,80.25,101)"
        )
        db.execute(
            "INSERT INTO paper_positions(account_id,stock_code,stock_name,quantity,cost_price) VALUES ('a','600000','test',100,1)"
        )
        db.execute(
            "INSERT INTO strategy_factory_scheduler_state(state_key,payload_json) VALUES ('legacy','{}')"
        )
    return path


@pytest.mark.asyncio
async def test_receipt_verification(tmp_path):
    adapter = SQLiteAdapter(path=tmp_path / "new.db")
    await adapter.initialize()
    try:
        async with adapter.acquire() as conn:
            assert (await verify_factory_schema(conn))["complete"]
            await conn.execute(f"DROP INDEX {INDEX}")
            report = await verify_factory_schema(conn)
            assert not report["complete"]
            assert "index:" + INDEX in report["receipt_errors"]
    finally:
        await adapter.close()


def test_upgrade_and_repeat(source, tmp_path, capsys):
    from strategy_factory.cli.upgrade_factory_schema import main

    with closing(sqlite3.connect(source)) as db:
        db.execute(f"DROP INDEX {INDEX}")
    original = source.read_bytes()

    def invoke(path, output=None):
        args = ["--db", str(path)]
        if output:
            args += ["--output", str(output)]
        assert main(args) == 0
        return json.loads(capsys.readouterr().out)

    before = invoke(source)
    assert before["before"]["pending"] == [INDEX]
    assert before["before"]["totals"]["paper_accounts.current_capital"] == "80.25"
    assert before["before"]["totals"]["paper_positions.quantity"] == "100"
    target = tmp_path / "copy"
    result = invoke(source, target)
    assert result["after"]["pending"] == []
    assert result["before"]["rows"] == result["after"]["rows"]
    assert result["after"] == invoke(target / "upgraded.db")["before"]
    assert invoke(target / "backup.db")["before"] == before["before"]
    assert (
        invoke(target / "upgraded.db", tmp_path / "again")["after"] == result["after"]
    )
    assert source.read_bytes() == original
    with closing(sqlite3.connect(target / "upgraded.db")) as db, db:
        assert db.execute(
            "SELECT payload_json FROM strategy_factory_scheduler_state WHERE state_key='legacy'"
        ).fetchone() == ("{}",)
        db.execute(
            "INSERT INTO strategy_factory_scheduler_state(state_key) VALUES ('new')"
        )


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE mcp_schema_migrations SET source_module='bad' WHERE namespace='strategy_runtime'",
        "PRAGMA user_version=999",
        "CREATE INDEX rogue ON strategy_factory_scheduler_state(payload_json)",
        "ALTER TABLE strategy_factory_run_artifacts ADD COLUMN extra TEXT",
        "DROP TABLE paper_positions",
    ],
)
def test_drift_blocks_before_writing(source, tmp_path, sql, capsys):
    from strategy_factory.cli.upgrade_factory_schema import main

    with closing(sqlite3.connect(source)) as db, db:
        db.execute(sql)
    original = source.read_bytes()
    output = tmp_path / "reject"
    assert main(["--db", str(source), "--output", str(output)]) == 1
    assert json.loads(capsys.readouterr().out)["error"]
    assert not output.exists() and source.read_bytes() == original


def test_interrupted_upgrade_retains_restorable_backup(
    source, tmp_path, monkeypatch, capsys
):
    from strategy_factory.cli import upgrade_factory_schema as cli

    with closing(sqlite3.connect(source)) as db:
        db.execute(f"DROP INDEX {INDEX}")
    original = source.read_bytes()
    output = tmp_path / "failed"
    apply = cli._apply

    def interrupt(db, pending):
        apply(db, pending)
        assert db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name=?", (INDEX,)
        ).fetchone()
        raise sqlite3.OperationalError("simulated interruption")

    monkeypatch.setattr(cli, "_apply", interrupt)
    assert cli.main(["--db", str(source), "--output", str(output)]) == 1
    assert "interruption" in (output / "failure.json").read_text()
    assert source.read_bytes() == original and not (output / "upgraded.db").exists()
    monkeypatch.undo()
    assert (
        cli.main(
            ["--db", str(output / "backup.db"), "--output", str(tmp_path / "restored")]
        )
        == 0
    )


def test_reject_same_totals_record_change(source, tmp_path, monkeypatch):
    from strategy_factory.cli import upgrade_factory_schema as cli

    def change(db, pending):
        db.execute("UPDATE paper_accounts SET name='other'")

    monkeypatch.setattr(cli, "_apply", change)
    with pytest.raises(ValueError, match="business_write"):
        cli.upgrade(source, tmp_path / "changed")
    with closing(sqlite3.connect(tmp_path / "changed/pending.db")) as db:
        assert db.execute("SELECT name FROM paper_accounts").fetchone() == ("demo",)


def test_missing_and_existing_paths(tmp_path, source):
    from strategy_factory.cli.upgrade_factory_schema import upgrade

    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        upgrade(missing)
    assert not missing.exists()
    with pytest.raises(FileExistsError):
        upgrade(source, tmp_path)


def test_all_receipt_indexes_and_old_reader(source, tmp_path):
    from strategy_factory.cli.upgrade_factory_schema import upgrade
    from strategy_factory.infrastructure.schema.runs import RECEIPT_INDEXES

    with closing(sqlite3.connect(source)) as db, db:
        for name in RECEIPT_INDEXES:
            db.execute(f"DROP INDEX {name}")
        db.execute(
            "INSERT INTO strategy_factory_run_artifacts(run_id,artifact_type,artifact_version) VALUES ('r','legacy','0')"
        )
    result = upgrade(source, tmp_path / "indexes")
    assert result["before"]["pending"] == sorted(RECEIPT_INDEXES)
    assert result["before"]["fingerprint"] == result["after"]["fingerprint"]
    with closing(sqlite3.connect(tmp_path / "indexes/upgraded.db")) as db:
        assert db.execute(
            "SELECT artifact_version,payload_hash FROM strategy_factory_run_artifacts"
        ).fetchone() == ("0", None)


def test_unregistered_table_during_upgrade(source, tmp_path, monkeypatch):
    from strategy_factory.cli import upgrade_factory_schema as cli

    monkeypatch.setattr(
        cli,
        "_apply",
        lambda db, pending: db.execute("CREATE TABLE unexpected(id INTEGER)"),
    )
    with pytest.raises(ValueError, match="unregistered_change"):
        cli.upgrade(source, tmp_path / "rogue")


@pytest.mark.asyncio
async def test_legacy_registry_upgrade_and_recorded_fingerprint(tmp_path):
    from aiask_quant_core.storage.sqlite import schema_strategy
    from aiask_quant_core.storage.sqlite.factory_schema_fingerprint import (
        record_factory_schema_fingerprint,
    )
    from strategy_factory.infrastructure.factory_schema import FACTORY_SCHEMA_SOURCE
    from strategy_factory.cli.upgrade_factory_schema import upgrade

    path = tmp_path / "legacy.db"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        async with db.acquire() as conn:
            assert schema_strategy.schema_owner() == FACTORY_SCHEMA_SOURCE
            before = await record_factory_schema_fingerprint(conn)
            await conn.execute(f"DROP INDEX {INDEX}")
            await schema_strategy.init_strategy_tables(conn)
            assert (await verify_factory_schema(conn))["complete"]
            assert not (await record_factory_schema_fingerprint(conn))["changed"]
    finally:
        await db.close()
    assert upgrade(path)["before"]["fingerprint"] == before["fingerprint"]
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute(
            "UPDATE mcp_schema_migrations SET checksum='invalid' WHERE namespace='factory_domain_structure'"
        )
    with pytest.raises(ValueError, match="fingerprint_drift"):
        upgrade(path)

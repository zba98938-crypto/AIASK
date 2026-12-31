import sqlite3
from contextlib import closing

import pytest


def test_isolation_gate_rejects_aliases_or_live_provider_before_first_write(tmp_path):
    from strategy_factory.cli.rehearse_factory import prepare
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    source = tmp_path / "frozen.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE frozen (k INTEGER)")
        db.execute("INSERT INTO frozen VALUES(1)")
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    old, new = tmp_path / "old", tmp_path / "new"
    called = []

    class Live:
        def __init__(self, *args, **kwargs):
            called.append(True)

    original = source.read_bytes()
    for second, provider in (
        (alias / "old", SQLiteAdapter),
        (new, Live),
        (tmp_path / "old/sub", SQLiteAdapter),
    ):
        with pytest.raises(ValueError):
            prepare(source, old, second, provider=provider)
        assert not old.exists() and not new.exists() and not called
    plan = prepare(source, old, new, provider=SQLiteAdapter)
    assert plan["mode"] == "isolated_replay" and not plan["business_eligible"]
    for folder in [old, new]:
        with closing(sqlite3.connect(folder / "paper.db")) as db, db:
            assert db.execute("SELECT k FROM frozen").fetchall() == [(1,)]
            db.execute("UPDATE frozen SET k=2")
    assert source.read_bytes() == original
    with pytest.raises((ValueError, FileExistsError)):
        prepare(source, old, new, provider=SQLiteAdapter)

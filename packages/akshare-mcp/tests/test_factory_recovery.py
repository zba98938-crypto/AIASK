"""Exercise SQLite recovery against a pinned snapshot, including uncheckpointed rows."""
from __future__ import annotations

import json
import runpy
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / 'scripts/diagnostics/check_factory_recovery.py'


def _run(source, *args):
    return subprocess.run([sys.executable, '-B', str(SCRIPT), str(source), *args],
                          cwd=source.parent, text=True, capture_output=True, timeout=30)


def test_uncheckpointed_ledger_round_trip(tmp_path):
    source = tmp_path / 'paper #1?.db'
    with closing(sqlite3.connect(source)) as con:
        assert con.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
        con.execute('PRAGMA wal_autocheckpoint=0')
        con.execute('CREATE TABLE paper_trades (id INTEGER PRIMARY KEY, value BLOB)')
        con.execute('CREATE TABLE events (id TEXT PRIMARY KEY) WITHOUT ROWID')
        con.execute('CREATE TABLE "other""table" (value)')
        con.execute('CREATE TABLE pending (id)')
        con.execute('PRAGMA user_version=12')
        con.execute('INSERT INTO paper_trades VALUES(3, ?)', (b"private-test-value",))
        con.executemany('INSERT INTO events VALUES (?)', [('B',), ('A',)])
        con.executemany('INSERT INTO "other""table" VALUES (?)', [(None,), (None,)])
        con.commit()
        con.execute('INSERT INTO paper_trades VALUES(4, NULL)')
        result = _run(source, '--require-populated', 'paper_trades', '--require-populated', 'events')
        assert result.returncode == 0, result.stderr
        assert 'private-test-value' not in result.stdout
        report = json.loads(result.stdout)
        assert report['verified'] and report['tables']['paper_trades']['rows'] == 1
        assert report['tables']['events']['rows'] == 2
        assert report['tables']['other"table']['rows'] == 2
        assert report['tables']['pending']['rows'] == 0
        assert report['nonempty_tables'] == 3
        assert con.execute('SELECT count(*) FROM paper_trades').fetchone()[0] == 2
        assert not any(f.name.startswith('recovery-') for f in tmp_path.iterdir())


@pytest.mark.parametrize('table', ['absent', 'pending'])
def test_empty_or_missing_required_evidence(tmp_path, table):
    source = tmp_path / 'market.db'
    with closing(sqlite3.connect(source)) as con:
        con.execute('CREATE TABLE pending (id)')
        con.execute('CREATE TABLE bars (price)')
        con.execute('INSERT INTO bars VALUES(123)')
        con.commit()
    report = _run(source, '--require-populated', table)
    assert report.returncode == 2
    payload = json.loads(report.stdout)
    assert not payload['verified'] and payload['missing_or_empty'] == [table]


def test_missing_database_does_not_create_it(tmp_path):
    path = tmp_path / 'absent.db'
    result = _run(path)
    assert result.returncode == 1 and not path.exists()
    assert json.loads(result.stdout)['verified'] is False


@pytest.mark.parametrize('change', [
    'UPDATE fills SET price=price+1',
    'CREATE INDEX changed ON fills(price)',
    'DELETE FROM fills WHERE rowid=1',
    'UPDATE fills SET rowid=99 WHERE rowid=2',
    'PRAGMA user_version=501',
])
@pytest.mark.parametrize('step', [1, 2])
def test_mismatch_at_either_copy_is_fatal(tmp_path, monkeypatch, change, step):
    source = tmp_path / 'data.sqlite'
    with closing(sqlite3.connect(source)) as con:
        con.execute('CREATE TABLE fills (price)')
        con.executemany('INSERT INTO fills VALUES (?)', [(4,), (4,)])
        con.commit()
    verify = runpy.run_path(str(SCRIPT))['verify_recovery']
    copy = verify.__globals__['_copy']
    copies = []

    def corrupt(connection, destination):
        copy(connection, destination)
        copies.append(destination)
        if len(copies) == step:
            with closing(sqlite3.connect(destination)) as writer:
                writer.execute(change)
                writer.commit()

    monkeypatch.setitem(verify.__globals__, '_copy', corrupt)
    with pytest.raises(RuntimeError, match='snapshot_mismatch' if step == 1 else 'restore_mismatch'):
        verify(source)
    assert len(copies) == step and all(not f.parent.exists() for f in copies)
    with closing(sqlite3.connect(source)) as con:
        assert con.execute('SELECT rowid,price FROM fills').fetchall() == [(1, 4), (2, 4)]


def test_concurrent_commit_does_not_change_pinned_view(tmp_path, monkeypatch):
    source = tmp_path / 'active.sqlite'
    verify = runpy.run_path(str(SCRIPT))['verify_recovery']
    copy = verify.__globals__['_copy']
    with closing(sqlite3.connect(source)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('CREATE TABLE fills (price)')
        writer.execute('INSERT INTO fills VALUES (95)')
        writer.commit()

        def insert_after_read(connection, destination):
            if destination.name == 'snapshot.db':
                writer.execute('INSERT INTO fills VALUES (97)')
                writer.commit()
            copy(connection, destination)

        monkeypatch.setitem(verify.__globals__, '_copy', insert_after_read)
        assert verify(source)['tables']['fills']['rows'] == 1
        assert writer.execute('SELECT count(*) FROM fills').fetchone()[0] == 2

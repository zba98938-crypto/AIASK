"""Check a SQLite backup and an independent restore against one read transaction.

The source is read-only. The two scratch databases and their SQLite sidecars
are discarded together. Output includes counts and hashes, never row values.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


def _reader(path: Path) -> sqlite3.Connection:
    uri = path.resolve(strict=True).as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        # BEGIN alone is deferred. Acquire the snapshot before any backup.
        db.execute('SELECT count(*) FROM sqlite_master').fetchone()
        return db
    except BaseException:
        db.close()
        raise


def _copy(connection: sqlite3.Connection, destination: Path) -> None:
    with closing(sqlite3.connect(destination)) as writer:
        connection.backup(writer)


def _fingerprint(rows):
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        # SQLite returns only tuples of scalar values here. Preserve storage
        # types, duplicate entries, field boundaries and embedded newlines.
        data = repr(row).encode('utf-8')
        digest.update(len(data).to_bytes(8, 'big'))
        digest.update(data)
        count += 1
    return {'rows': count, 'sha256': digest.hexdigest()}


def _inventory(db: sqlite3.Connection) -> dict:
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise RuntimeError('integrity_check_failed')
    schema = db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')
    schema_hash = _fingerprint(schema)['sha256']
    tables = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        quoted = '"' + name.replace('"', '""') + '"'
        fields = {row[1].lower() for row in db.execute(f'PRAGMA table_xinfo({quoted})')}
        alias = next((key for key in ('rowid', '_rowid_', 'oid') if key not in fields), None)
        # Online backup preserves the primary b-tree. Force a table scan so
        # planner changes cannot select a covering index in a different order.
        query = f'SELECT * FROM {quoted} NOT INDEXED'
        if alias:
            try:
                rows = db.execute(f'SELECT {alias}, * FROM {quoted} NOT INDEXED')
            except sqlite3.OperationalError as exc:
                if str(exc) != f'no such column: {alias}':
                    raise
                rows = db.execute(query)  # WITHOUT ROWID
        else:
            rows = db.execute(query)
        tables[name] = _fingerprint(rows)
    if not any(not k.startswith('sqlite_') for k in tables):
        raise RuntimeError('empty_schema')
    return {
        'schema_sha256': schema_hash,
        'user_version': db.execute('PRAGMA user_version').fetchone()[0],
        'application_id': db.execute('PRAGMA application_id').fetchone()[0],
        'tables': tables,
    }


def verify_recovery(source: Path, required=()) -> dict:
    """Validate both copies. A required empty table leaves the drill unverified."""
    with tempfile.TemporaryDirectory(prefix='recovery-') as directory:
        snapshot = Path(directory) / 'snapshot.db'
        restored = Path(directory) / 'restored.db'
        with closing(_reader(source)) as original:
            expected = _inventory(original)
            _copy(original, snapshot)
        with closing(_reader(snapshot)) as saved:
            if _inventory(saved) != expected:
                raise RuntimeError('snapshot_mismatch')
            _copy(saved, restored)
        with closing(_reader(restored)) as recovered:
            if _inventory(recovered) != expected:
                raise RuntimeError('restore_mismatch')
    tables = expected['tables']
    missing = sorted(name for name in set(required) if not tables.get(name, {}).get('rows'))
    return {
        **expected,
        'verified': not missing,
        'missing_or_empty': missing,
        'nonempty_tables': sum(t['rows'] > 0 for t in tables.values()),
        'backup_matches': True,
        'restore_matches': True,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('--require-populated', action='append', default=[], metavar='TABLE')
    args = parser.parse_args(argv)
    try:
        report = verify_recovery(args.database, args.require_populated)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print(json.dumps({'verified': False, 'reason': reason}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0 if report['verified'] else 2


if __name__ == '__main__':
    raise SystemExit(main())

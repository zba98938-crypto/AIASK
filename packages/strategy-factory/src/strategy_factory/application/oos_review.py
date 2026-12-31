"""Explicit durable review separate from the read-only holdout audit."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from ..infrastructure.holdout_seals import canonical_json, database_utc_now, decode_seal, json_digest
from .oos_maturity import evaluate_sealed_holdout


_SCHEMA = """
CREATE TABLE IF NOT EXISTS holdout_review_events (
    seal_id TEXT NOT NULL REFERENCES strategy_holdout_seals(seal_id),
    sequence INTEGER NOT NULL, observed_at TEXT NOT NULL, state TEXT NOT NULL,
    body TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(seal_id, sequence)
);
CREATE UNIQUE INDEX IF NOT EXISTS holdout_review_terminal ON holdout_review_events(seal_id)
WHERE state='reviewed';
CREATE TRIGGER IF NOT EXISTS holdout_review_events_no_update BEFORE UPDATE ON holdout_review_events
BEGIN SELECT RAISE(ABORT,'immutable_review'); END;
CREATE TRIGGER IF NOT EXISTS holdout_review_events_no_delete BEFORE DELETE ON holdout_review_events
BEGIN SELECT RAISE(ABORT,'immutable_review'); END;
"""


def _connect(database):
    db = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=rw', uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


def _read(db, seal_id):
    row = db.execute('SELECT * FROM strategy_holdout_seals WHERE seal_id=?', (seal_id,)).fetchone()
    if row is None:
        raise ValueError('holdout_seal_missing')
    seal = decode_seal(row)
    history = []
    for row in db.execute('SELECT * FROM holdout_review_events WHERE seal_id=? ORDER BY sequence', (seal_id,)):
        event = json.loads(row['body'])
        if (json_digest(event) != row['checksum'] or event['snapshot_sha256'] != seal['snapshot_sha256']
                or event['previous'] != (history[-1]['checksum'] if history else None)
                or row['sequence'] != len(history) + 1
                or any(row[key] != event[key] for key in ('seal_id','observed_at','state','sequence'))):
            raise ValueError('holdout_review_digest_mismatch')
        history.append({**event, 'checksum': row['checksum']})
    return seal, history


def _append(db, seal, history, state, **fields):
    now = database_utc_now(db)
    body = dict(seal_id=seal['seal_id'], candidate_id=seal['candidate_id'], source_run_id=seal['source_run_id'],
                snapshot_sha256=seal['snapshot_sha256'], observed_at=now, state=state,
                previous=history[-1]['checksum'] if history else None, sequence=len(history)+1,
                quality_admission_granted=False, **fields)
    db.execute('INSERT INTO holdout_review_events VALUES (?,?,?,?,?,?)',
               (seal['seal_id'], body['sequence'], now, state, canonical_json(body), json_digest(body)))
    return _read(db, seal['seal_id'])[1][-1]


def _verify_files(report):
    folder = Path(report['evidence_directory'])
    if json.loads((folder/'report.json').read_text()) != report:
        raise ValueError('holdout_review_report_mismatch')
    for name, key in [('seal','seal_evidence'),('engine-results','engine_results'),
                      ('raw-inputs','raw_input_snapshot'),('replay-inputs','replay_input_snapshot')]:
        if json_digest(json.loads((folder/(name+'.json')).read_text())) != report[key+'_sha256']:
            raise ValueError('holdout_review_artifact_mismatch')


async def review_sealed_holdout(database, seal_id, evidence_dir, *, timeout=60):
    """Claim once, audit outside the transaction, then fence and verify the write."""
    claim = uuid4().hex
    with closing(_connect(database)) as db, db:
        db.executescript(_SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        seal, history = _read(db, seal_id)
        last = history[-1] if history else {}
        if last.get('state') == 'reviewed':
            _verify_files(last['report'])
            return last
        if last.get('state') == 'replaying' and db.execute(
            "SELECT julianday('now') < julianday(?)", (last['lease_until'],)
        ).fetchone()[0]:
            return last
        ttl = 60 + max(1,int(timeout)) * len(seal['snapshot']['target_codes'])
        expiry = db.execute("SELECT datetime('now', ?)", (f'+{ttl} seconds',)).fetchone()[0]
        _append(db, seal, history, 'replaying', claim=claim, lease_until=expiry)
    report = await evaluate_sealed_holdout(database, seal_id, evidence_dir, replay=True, timeout=timeout)
    with closing(_connect(database)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        seal, history = _read(db, seal_id)
        if history[-1].get('claim') != claim or history[-1]['state'] != 'replaying':
            raise RuntimeError('holdout_review_stale_claim')
        if report['status'] != 'measured':
            state = 'waiting' if report['status']=='sealed_pending' else 'unavailable'
            return _append(db, seal, history, state, reason=report['reason'], report=report)
        if (report['snapshot_sha256'] != seal['snapshot_sha256'] or report['candidate_id'] != seal['candidate_id']
                or report['measurement']['tested_object_hash'] != seal['snapshot']['tested_object_hash']):
            raise ValueError('holdout_review_binding_mismatch')
        _verify_files(report)
        return _append(db, seal, history, 'reviewed', report=report,
                       review='positive_net_return' if report['total_return'] > 0 else 'nonpositive_net_return',
                       admission='requires_separate_quality_gate')

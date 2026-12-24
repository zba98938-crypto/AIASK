"""Compare SQLite objects with reviewed versioned manifests without initializing a database."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from .schema_base import _schema_sql_tokens

MANIFESTS = Path(__file__).with_name("schema_manifests")
OBJECTS_SQL = """SELECT type, name, sql FROM sqlite_schema
                 WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"""
LEDGER_SQL = """SELECT migration_key, checksum FROM mcp_schema_migrations
                WHERE namespace='app_core' ORDER BY migration_key"""


def load_manifest(name: str) -> dict:
    return json.loads((MANIFESTS / f"{name}.v1.json").read_bytes())


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def object_digests(rows, expected: Mapping[str, str]) -> dict[str, str]:
    """Hash only named objects. Ignore whitespace and comments, preserve SQL literals."""
    observed = {}
    for row in rows:
        key = f"{row['type']}:{row['name']}"
        if key in expected:
            observed[key] = _digest(_schema_sql_tokens(row["sql"]))
    return observed


def file_errors(scripts: Mapping[str, str], manifest: Mapping[str, dict]) -> list[str]:
    reasons = []
    for key in sorted(manifest.keys() | scripts.keys()):
        if key not in manifest:
            reasons.append(f"unversioned_sql:{key}")
        elif key not in scripts:
            reasons.append(f"missing_sql:{key}")
        elif hashlib.sha256(scripts[key].encode()).hexdigest() != manifest[key]["sha256"]:
            reasons.append(f"changed_sql:{key}")
    return reasons


def _read_report(conn: sqlite3.Connection, factory: Mapping[str, str] | None) -> dict:
    from .schema_app_core import migration_scripts

    versions = load_manifest("app_core")
    reasons = file_errors(migration_scripts(), versions)
    rows = conn.execute(OBJECTS_SQL).fetchall()
    applied = {}
    if not any(r["type"] == "table" and r["name"] == "mcp_schema_migrations" for r in rows):
        reasons.append("migration_ledger_missing")
    else:
        for key, value in conn.execute(LEDGER_SQL):
            if not isinstance(key, str):
                reasons.append("invalid_migration_key")
                continue
            if key in applied:
                reasons.append(f"duplicate_migration:{key}")
            applied[key] = value
    for key in sorted(applied.keys() | versions.keys()):
        if key not in versions:
            reasons.append(f"unsupported_migration:{key}")
        elif key not in applied:
            reasons.append(f"pending_migration:{key}")
        elif applied[key] != versions[key]["sha256"]:
            reasons.append(f"checksum_mismatch:{key}")
    app = load_manifest("ledger")
    for key in sorted(versions):
        app.update(versions[key]["objects"])
    owners = {"app_core": app, "market": load_manifest("market"), "vector": load_manifest("vector")}
    if factory is not None:
        owners["factory"] = factory
    summary = {}
    for owner, expected in owners.items():
        if not expected:
            reasons.append(f"empty_manifest:{owner}")
        actual = object_digests(rows, expected)
        for key in sorted(expected):
            if key not in actual:
                reasons.append(f"missing:{owner}:{key}")
            elif actual[key] != expected[key]:
                reasons.append(f"changed:{owner}:{key}")
        summary[owner] = {"count": len(actual), "expected_count": len(expected),
                          "fingerprint": _digest(actual), "expected_fingerprint": _digest(expected)}
    return {"ok": not reasons, "blocking_reasons": reasons, "applied_versions": sorted(applied), "owners": summary}


def audit_database(path: Path | str, *, factory: Mapping[str, str] | None = None) -> dict:
    """Report structure, never seed or repair. All observations use a single read snapshot."""
    database = Path(path).expanduser().resolve()
    if not database.is_file():
        return {"ok": False, "blocking_reasons": ["database_missing"]}
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            return _read_report(conn, factory)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        return {"ok": False, "blocking_reasons": [f"audit_unavailable:{type(exc).__name__}"], "detail": str(exc)}

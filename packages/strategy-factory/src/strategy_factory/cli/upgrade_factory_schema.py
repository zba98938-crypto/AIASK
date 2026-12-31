"""Audit an offline SQLite database. With --output, upgrade only a new copy."""

from __future__ import annotations

import argparse
from contextlib import closing
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3

from aiask_quant_core.storage.sqlite.factory_schema_fingerprint import (
    FACTORY_FINGERPRINT_NAMESPACE,
    fingerprint_schema,
    is_factory_table,
)
from aiask_quant_core.storage.sqlite.schema_audit import _read_report
from ..infrastructure.factory_schema import (
    FACTORY_SCHEMA_MIGRATION_KEY,
    FACTORY_SCHEMA_NAMESPACE,
    FACTORY_SCHEMA_SOURCE,
)
from ..infrastructure.schema.runs import RECEIPT_INDEXES

AMOUNTS = {
    "paper_accounts": ("initial_capital", "current_capital", "total_value"),
    "paper_positions": ("quantity",),
    "paper_trades": ("quantity", "amount", "commission"),
}


def _quoted(name):
    return '"' + name.replace('"', '""') + '"'


def _snapshot(db):
    db.row_factory = sqlite3.Row
    if [r[0] for r in db.execute("PRAGMA quick_check")] != ["ok"]:
        raise ValueError("integrity_check_failed")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != 0:
        raise ValueError(f"unsupported_user_version:{version}")
    manifest = json.loads(
        (
            Path(__file__).resolve().parents[1] / "infrastructure/factory.v1.json"
        ).read_bytes()
    )
    audit = _read_report(db, manifest)
    pending = []
    for reason in audit["blocking_reasons"]:
        key = reason.removeprefix("missing:factory:index:")
        if key == reason or key not in RECEIPT_INDEXES:
            raise ValueError(reason)
        pending.append(key)
    key = FACTORY_SCHEMA_MIGRATION_KEY
    owner = FACTORY_SCHEMA_SOURCE
    namespace = FACTORY_SCHEMA_NAMESPACE
    checksum = hashlib.sha256(f"{namespace}:{key}:{owner}".encode()).hexdigest()
    records = db.execute(
        "SELECT migration_key,source_module,checksum FROM mcp_schema_migrations WHERE namespace=?",
        (namespace,),
    )
    if [tuple(r) for r in records] != [(key, owner, checksum)]:
        raise ValueError("invalid_factory_checkpoint")
    rows = {}
    schema = {}
    totals = {}
    for kind, name, table in db.execute(
        "SELECT type,name,tbl_name FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name"
    ):
        factory = is_factory_table(table)
        if factory and f"{kind}:{name}" not in manifest:
            raise ValueError(f"unregistered:{kind}:{name}")
        if kind != "table" or not (
            factory or name.startswith("paper_") or name == "mcp_schema_migrations"
        ):
            continue
        q = _quoted(name)
        rows[name] = db.execute(f"SELECT count(*) FROM {q}").fetchone()[0]
        if factory:
            schema[name] = sorted(
                [
                    dict(
                        name=r["name"],
                        type=r["type"].upper(),
                        notnull=r["notnull"],
                        pk=r["pk"],
                    )
                    for r in db.execute(f"PRAGMA table_info({q})")
                ],
                key=lambda c: c["name"],
            )
        for field in AMOUNTS.get(name, ()):
            total = Decimal(0)
            missing = 0
            for (value,) in db.execute(f"SELECT {field} FROM {q}"):
                if value is None:
                    missing += 1
                    continue
                if (
                    not isinstance(value, (float, int))
                    or not Decimal(str(value)).is_finite()
                ):
                    raise ValueError(f"invalid_numeric:{name}.{field}")
                total += Decimal(str(value))
            totals[f"{name}.{field}"] = str(total) if rows[name] > missing else None
            totals[f"{name}.{field}.null_count"] = missing
    if not AMOUNTS.keys() <= rows.keys():
        raise ValueError("missing_paper_ledger")
    fingerprint = fingerprint_schema(schema)
    for entry in db.execute(
        "SELECT migration_key,checksum,source_module FROM mcp_schema_migrations WHERE namespace=?",
        (FACTORY_FINGERPRINT_NAMESPACE,),
    ):
        if tuple(entry) != (
            "factory_domain_v1",
            fingerprint,
            "aiask_quant_core.storage.sqlite.factory_schema_fingerprint",
        ):
            raise ValueError("factory_fingerprint_drift")
    return dict(
        user_version=version,
        versions=audit["applied_versions"],
        owner=owner,
        migration_key=key,
        checksum=checksum,
        fingerprint=fingerprint,
        objects=audit["owners"],
        rows=rows,
        totals=totals,
        pending=sorted(pending),
    )


def _inventory(db):
    # Compare every object, including extension objects outside the factory.
    return {
        (kind, name): (table, sql)
        for kind, name, table, sql in db.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema"
        )
    }


def _apply(db, pending):
    for index in pending:
        db.execute(RECEIPT_INDEXES[index])


def _read(path):
    return closing(
        sqlite3.connect(
            path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=5
        )
    )


def _copy(src, path):
    with closing(sqlite3.connect(path)) as dst:
        src.backup(dst)


def _write(path, report):
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def upgrade(source, output=None):
    with _read(source) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        before = _snapshot(db)
        if output is None:
            return {"ok": True, "mode": "preflight", "before": before}
        output.mkdir(mode=0o700)
        backup = output / "backup.db"
        work = output / "pending.db"
        try:
            _write(output / "before.json", before)
            _copy(db, backup)
            with _read(backup) as saved:
                if _snapshot(saved) != before:
                    raise ValueError("backup_mismatch")
                _copy(saved, work)
            with closing(sqlite3.connect(work)) as copy, copy:
                copy.execute("BEGIN IMMEDIATE")
                inventory = _inventory(copy)
                _apply(copy, before["pending"])
                if copy.total_changes:
                    raise ValueError("business_write")
                updated = _inventory(copy)
                additions = {("index", name) for name in before["pending"]}
                if updated.keys() - inventory.keys() != additions or any(
                    updated.get(key) != value for key, value in inventory.items()
                ):
                    raise ValueError("unregistered_change")
                after = _snapshot(copy)
                objects = dict(before["objects"])
                factory = objects["factory"]
                objects["factory"] = dict(
                    factory,
                    count=factory["expected_count"],
                    fingerprint=factory["expected_fingerprint"],
                )
                expected = dict(before, pending=[], objects=objects)
                if after != expected:
                    raise ValueError("migration_reconciliation_failed")
            with _read(work) as reopened:
                if _snapshot(reopened) != after:
                    raise ValueError("readback_failed")
            _write(output / "after.json", after)
            work.rename(output / "upgraded.db")
        except Exception as exc:
            _write(
                output / "failure.json", {"error": str(exc), "type": type(exc).__name__}
            )
            raise
    return {"ok": True, "mode": "copy", "before": before, "after": after}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument(
        "--output", type=Path, help="new private directory for backup and upgraded copy"
    )
    args = parser.parse_args(argv)
    try:
        report = upgrade(args.db, args.output)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        report = {"ok": False, "error": str(exc), "type": type(exc).__name__}
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

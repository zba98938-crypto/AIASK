"""Prepare two new, isolated paper copies of one frozen offline SQLite input."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

from aiask_quant_core.storage.sqlite import SQLiteAdapter
from .upgrade_factory_schema import _read, _copy


def _checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(source, old, new, *, provider):
    if provider is not SQLiteAdapter:
        raise ValueError("offline_sqlite_only")
    source = source.resolve(strict=True)
    old, new = old.resolve(), new.resolve()
    if old.is_relative_to(new) or new.is_relative_to(old):
        raise ValueError("overlapping_rehearsal_paths")
    for folder in (old, new):
        if (
            folder.exists()
            or not folder.parent.is_dir()
            or folder.is_relative_to(source)
        ):
            raise ValueError("new_private_directory_required")
    with _read(source) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("invalid_snapshot")
        plan = dict(
            mode="isolated_replay",
            business_eligible=False,
            provider=provider.__module__ + "." + provider.__name__,
            initial_version=db.execute("PRAGMA user_version").fetchone()[0],
            copies={},
        )
        for name, folder in (("old", old), ("new", new)):
            folder.mkdir(mode=0o700)
            path = folder / "paper.db"
            _copy(db, path)
            plan["copies"][name] = dict(path=str(path), sha256=_checksum(path))
        if plan["copies"]["old"]["sha256"] != plan["copies"]["new"]["sha256"]:
            raise ValueError("watermark_mismatch")
        for folder in (old, new):
            (folder / "rehearsal.json").write_text(
                json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "old", "new"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args(argv)
    try:
        report = prepare(args.source, args.old, args.new, provider=SQLiteAdapter)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps(dict(status="blocked", error=str(exc))))
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

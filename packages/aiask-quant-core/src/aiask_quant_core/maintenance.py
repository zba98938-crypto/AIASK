"""Dependency-free file and SQLite access for project maintenance commands."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from typing import TextIO

from .runtime_paths import project_path, resolve_sqlite_path


@contextmanager
def open_readonly(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """Keep live WAL data visible. Never create a missing database."""
    path = Path(db_path).expanduser().resolve() if db_path else resolve_sqlite_path()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA query_only = ON")
        yield db
    finally:
        db.close()


def report_path(value: str | Path, *, source: Path | None = None) -> Path:
    """Validate an output, including any symlinks and database companions."""
    target = project_path(value, name="report output")
    if source is not None:
        for suffix in ("", "-wal", "-journal", "-shm"):
            peer = Path(str(source) + suffix)
            if target == peer or (target.exists() and peer.exists() and target.samefile(peer)):
                raise ValueError("report output would overwrite the source database or a companion file")
    if target.exists() and not target.is_file():
        raise ValueError("report output is not a regular file")
    return target


@contextmanager
def atomic_text_output(value: str | Path, *, source: Path | None = None) -> Iterator[TextIO]:
    """Replace a report only after a successful write in its own directory."""
    path = report_path(value, source=source)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete_on_close=False,
    ) as output:
        yield output
        output.close()
        Path(output.name).replace(path)


def table_names(db: sqlite3.Connection) -> list[str]:
    return [
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]


def quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'

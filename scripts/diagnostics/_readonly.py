"""Shared read-only SQLite access for repository diagnostic commands."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys

# Direct script execution must resolve this checkout, rather than a stale
# editable installation. Only the dependency-free runtime path module is used.
_SOURCE = Path(__file__).resolve().parents[2] / "packages/aiask-quant-core/src"
if _SOURCE.is_dir() and str(_SOURCE) not in sys.path:
    sys.path.insert(0, str(_SOURCE))

from aiask_quant_core.runtime_paths import resolve_sqlite_path


@contextmanager
def open_readonly(db_path: str | Path | None = None):
    path = Path(db_path).expanduser().resolve() if db_path else resolve_sqlite_path()
    # mode=ro also prevents accidental creation when the configured DB is absent.
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        yield connection
    finally:
        connection.close()

"""Resolve existing factory inputs without creating the runtime on import."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _integration_paths import default_sqlite_path, runtime_path  # noqa: E402
from diagnostics._readonly import open_readonly  # noqa: E402

DB_PATH = default_sqlite_path()
__all__ = ["DB_PATH", "SCRIPTS_DIR", "open_readonly", "runtime_path"]

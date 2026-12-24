from __future__ import annotations

from pathlib import Path

from aiask_quant_core.runtime_paths import (
    resolve_sqlite_path_with_source,
    runtime_db_path,
)


def default_aiask_sqlite_path(filename: str = "akshare_mcp.sqlite3") -> Path:
    return runtime_db_path(filename)


def configured_sqlite_path(filename: str = "akshare_mcp.sqlite3") -> tuple[Path, list[str]]:
    path, source = resolve_sqlite_path_with_source(filename)
    return path, [source]


def sqlite_readiness() -> tuple[Path | None, list[str], bool, str | None]:
    """Reject bad configuration before creating directories. Never replace an existing probe."""
    import os
    import tempfile

    try:
        path, sources = configured_sqlite_path()
    except (OSError, ValueError, RuntimeError) as exc:
        keys = [key for key in ("AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH", "AIASK_RUNTIME_HOME")
                if os.getenv(key, "").strip()]
        return None, keys, False, str(exc)
    try:
        if path.exists() and (not path.is_file() or not os.access(path, os.W_OK)):
            return path, sources, False, "SQLite target is not a writable file"
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".aiask-probe-") as handle:
            handle.write(b"ok")
        return path, sources, True, None
    except OSError as exc:
        return path, sources, False, str(exc)

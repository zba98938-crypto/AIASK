"""Agent-managed state uses the same project boundary as factory storage."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from aiask_quant_core.runtime_paths import configured_path, project_database_path, project_directory, project_path


def aiask_agent_home() -> Path:
    return configured_path("AIASK_AGENT_HOME", ".aiask-local/agent")


def agent_path(*parts: str) -> Path:
    """Check the complete destination, including existing links below Agent home."""
    return project_path(aiask_agent_home().joinpath(*parts), name="Agent storage")


def explicit_store_path(value: str | Path) -> Path:
    """Keep named inputs readable and anchor relative paths for both reads and writes.

    Stores check the final destination again with project_path at each write.
    """
    path = Path(value).expanduser()
    return path if path.is_absolute() else project_directory() / path


def default_state_db_path() -> Path:
    return configured_path("AIASK_AGENT_STATE_DB", aiask_agent_home() / "state.sqlite3")


def default_intent_db_path() -> Path:
    return configured_path("AIASK_AGENT_INTENT_DB", aiask_agent_home() / "action_intents.sqlite3")


def default_quant_research_db_path(state_path: Path | str | None = None) -> Path:
    base = Path(state_path).expanduser().parent if state_path else aiask_agent_home()
    return configured_path("AIASK_AGENT_QUANT_RESEARCH_DB", base / "quant_research.sqlite3")


def connect_agent_db(path: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Check at open, even when a store or a previous connection was created earlier."""
    database = project_database_path(path, name="Agent database")
    if str(database) != ":memory:":
        database.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(database), timeout=30, check_same_thread=check_same_thread)

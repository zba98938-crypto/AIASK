"""Agent-managed state uses the same project boundary as factory storage."""
from __future__ import annotations

from pathlib import Path

from aiask_quant_core.runtime_paths import configured_path


def aiask_agent_home() -> Path:
    return configured_path("AIASK_AGENT_HOME", ".aiask-local/agent")


def default_state_db_path() -> Path:
    return configured_path("AIASK_AGENT_STATE_DB", aiask_agent_home() / "state.sqlite3")


def default_intent_db_path() -> Path:
    return configured_path("AIASK_AGENT_INTENT_DB", aiask_agent_home() / "action_intents.sqlite3")


def default_quant_research_db_path() -> Path:
    return configured_path("AIASK_AGENT_QUANT_RESEARCH_DB", aiask_agent_home() / "quant_research.sqlite3")

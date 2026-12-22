"""The fixed set of importable runner modules shared by hosts and supervisors."""

from __future__ import annotations

import os
import sys
from importlib.util import find_spec
from pathlib import Path

FACTORY_RUNNERS = {
    "strategy_factory": "strategy_factory.cli.run_strategy_factory",
    "factor_mining": "strategy_factory.cli.run_factor_mining_factory",
    "incubation": "strategy_factory.cli.run_incubation_factory",
    "market_event_ingest": "strategy_factory.cli.run_market_event_ingest",
}
SIDECAR_RUNNERS = {"signal_tracker": "strategy_factory.cli.run_signal_tracker"}
ALL_RUNNERS = {**FACTORY_RUNNERS, **SIDECAR_RUNNERS}


def runner_path(module_name: str) -> Path | None:
    """Resolve an installed entry point without importing runtime providers."""
    try:
        spec = find_spec(module_name)
    except (ImportError, ValueError):
        return None
    return Path(spec.origin) if spec and spec.origin else None


def runner_python(explicit: str | None = None, *, require_explicit: bool = False) -> str:
    """Choose an interpreter without resolving environment-entrypoint symlinks."""
    for value in (explicit, os.getenv("AIASK_FACTORY_PYTHON"), os.getenv("AIASK_VENV_PYTHON")):
        if value and value.strip():
            return os.path.expanduser(value.strip())
    if require_explicit:
        raise SystemExit(
            "Set --python, AIASK_FACTORY_PYTHON, or AIASK_VENV_PYTHON to a Python "
            ">=3.12,<3.14 AIASK interpreter. This supervisor does not fall back to the "
            "current interpreter or PATH python."
        )
    return sys.executable

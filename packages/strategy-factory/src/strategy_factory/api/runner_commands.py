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


def runner_environment() -> dict[str, str]:
    """Installed launches use the child interpreter. Source launches select one tree."""
    from aiask_quant_core.runtime_paths import checkout_sources, is_checkout_source, select_pythonpath

    env = os.environ.copy()
    raw = env.get("AIASK_PROJECT_ROOT", "").strip()
    if raw:
        root = Path(raw).expanduser().resolve()
        env["AIASK_PROJECT_ROOT"] = str(root)
        sources = checkout_sources(root)
    else:
        # No opt-in to source injection. Only keep already exported paths of
        # the running checkout, never a different checkout or parent editable.
        origin = Path(__file__).resolve().parents[2]
        inherited = env.get("PYTHONPATH", "").split(os.pathsep)
        sources = [entry for entry in inherited if entry and is_checkout_source(entry)
                   and is_checkout_source(str(origin))
                   and Path(entry).resolve().parent.parent == origin.parent.parent]
    select_pythonpath(env, sources)
    return env

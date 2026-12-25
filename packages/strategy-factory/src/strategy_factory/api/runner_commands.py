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
    root = Path(raw).expanduser().resolve() if raw else None
    if root is not None:
        env["AIASK_PROJECT_ROOT"] = str(root)

    # An installed interpreter can use the checkout as its state root. That
    # must not silently opt its children into a different build of the code.
    module = Path(__file__).resolve()
    origin = module.parents[2]
    sources = []
    if is_checkout_source(str(origin)):
        checkout = origin.parents[2]
        if root is not None:
            if root != checkout and (root / module.relative_to(checkout)).is_file():
                raise ValueError("AIASK_PROJECT_ROOT selects a different factory checkout")
            sources = checkout_sources(root)
        else:
            # Without an explicit project only pass on this tree's exported paths.
            sources = [
                entry for entry in env.get("PYTHONPATH", "").split(os.pathsep)
                if entry and is_checkout_source(entry)
                and Path(entry).expanduser().resolve().parent.parent == origin.parent.parent
            ]
    select_pythonpath(env, sources)
    return env

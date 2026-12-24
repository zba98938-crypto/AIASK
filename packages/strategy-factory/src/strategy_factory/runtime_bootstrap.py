"""Lightweight runtime bootstrap for factory runner scripts.

This module must stay stdlib-only so runner scripts can import it before
runtime dependencies are available in the current interpreter.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import logging
import os
import sys
from pathlib import Path
from typing import Iterable, Sequence

from .api.runner_commands import runner_python

logger = logging.getLogger(__name__)

DEFAULT_RUNTIME_MODULES: tuple[str, ...] = ("numpy", "pandas", "httpx", "anyio")
DEFAULT_RUNTIME_DISTRIBUTIONS: tuple[str, ...] = (
    "strategy-factory",
    "aiask-quant-core",
)

def _is_direct_script_invocation(script_path: Path, argv: Sequence[str] | None = None) -> bool:
    args = list(argv or sys.argv[1:])
    if not sys.argv:
        return False
    current = Path(sys.argv[0]).resolve()
    target = Path(script_path).resolve()
    if current == target:
        return True
    if current.name.lower().startswith("pytest"):
        return False
    if args:
        first = str(args[0] or "").strip()
        if first.endswith(".py"):
            try:
                return Path(first).resolve() == target
            except Exception as _swallowed:
                logger.warning("packages/strategy-factory/src/strategy_factory/runtime_bootstrap.py:50: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                return False
    return False


def missing_runtime_modules(module_names: Iterable[str] = DEFAULT_RUNTIME_MODULES) -> list[str]:
    missing: list[str] = []
    for raw_name in module_names:
        name = str(raw_name or "").strip()
        if not name:
            continue
        if importlib.util.find_spec(name) is None:
            missing.append(name)
    return missing


def missing_runtime_distributions(
    distribution_names: Iterable[str] = DEFAULT_RUNTIME_DISTRIBUTIONS,
) -> list[str]:
    missing: list[str] = []
    for raw_name in distribution_names:
        name = str(raw_name or "").strip()
        if not name:
            continue
        try:
            importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
    return missing


def require_runtime(
    module_names: Sequence[str] = DEFAULT_RUNTIME_MODULES,
    distribution_names: Sequence[str] = (),
) -> None:
    """Fail before starting a cycle. Development trees need no wheel metadata."""
    missing = list(dict.fromkeys([
        *missing_runtime_modules(module_names),
        *missing_runtime_distributions(distribution_names),
    ]))
    if missing:
        raise SystemExit(
            f"AIASK factory runtime missing requirements under {sys.executable}: "
            f"{', '.join(missing)}. Select an interpreter with these dependencies "
            "using AIASK_FACTORY_PYTHON or AIASK_VENV_PYTHON."
        )


def ensure_factory_runtime(
    project_root: Path,
    script_path: Path,
    argv: Sequence[str] | None = None,
    *,
    module_names: Sequence[str] = DEFAULT_RUNTIME_MODULES,
    distribution_names: Sequence[str] = DEFAULT_RUNTIME_DISTRIBUTIONS,
    editable_packages: Sequence[str] = (),
    uv_project: str | Path | None = None,
) -> None:
    """Preflight legacy direct scripts. Old installation hints are ignored."""
    if not _is_direct_script_invocation(script_path, argv):
        return
    python = runner_python()
    if os.path.abspath(python) != os.path.abspath(sys.executable):
        args = list(sys.argv[1:] if argv is None else argv)
        try:
            os.execv(python, [python, str(Path(script_path).resolve()), *args])
        except OSError as exc:
            raise SystemExit(f"AIASK factory interpreter unavailable: {python}: {exc}") from exc
    require_runtime(module_names, distribution_names)

"""Resolve project-managed state without depending on the operator's home.

This module is stdlib-only so the source-tree launchers and test bootstrap can
use it before selecting an interpreter or importing the application.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def checkout_sources(root: Path) -> list[str]:
    """Only startup code selects source roots. Never follow a link to a sibling tree."""
    packages = root.expanduser().resolve() / "packages"
    sources = []
    for src in sorted(packages.glob("*/src")):
        if not src.is_dir():
            continue
        # Minimal source bundles used by the shell preflight carry only the
        # stdlib path resolver, not a distribution manifest.
        if not (src.parent / "pyproject.toml").is_file() and not (src / "aiask_quant_core/runtime_paths.py").is_file():
            continue
        if src.resolve() != src:
            raise ValueError(f"package source must belong to the selected checkout: {src}")
        sources.append(str(src))
    return sources


def is_checkout_source(value: str) -> bool:
    path = Path(value).expanduser().resolve()
    return path.name == "src" and path.parent.parent.name == "packages"


def select_pythonpath(env: dict[str, str], sources: list[str]) -> None:
    """Replace all checkout entries, even for packages absent in a partial tree."""
    inherited = env.get("PYTHONPATH", "").split(os.pathsep)
    other = [entry for entry in inherited if entry and not is_checkout_source(entry)]
    paths = list(dict.fromkeys([*sources, *other]))
    if paths:
        env["PYTHONPATH"] = os.pathsep.join(paths)
    else:
        env.pop("PYTHONPATH", None)


def _project_directory(path: Path) -> Path:
    """A linked checkout inside .worktrees shares its containing project."""
    if path.parent.name == ".worktrees" and (path.parent.parent / ".git").is_dir():
        return path.parent.parent
    return path


def _source_project() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "packages/aiask-quant-core/src/aiask_quant_core/runtime_paths.py").is_file():
            return _project_directory(parent)
        if parent.name == ".aiask-local":
            return parent.parent
    return None


_SOURCE_PROJECT = _source_project()


def project_directory() -> Path:
    """Resolve the selected checkout, or an explicitly rooted installed host."""
    selected = os.getenv("AIASK_PROJECT_ROOT", "").strip()
    if selected:
        root = _project_directory(Path(selected).expanduser().resolve())
        if _SOURCE_PROJECT is not None and not root.is_relative_to(_SOURCE_PROJECT):
            raise ValueError("AIASK_PROJECT_ROOT is outside the active project")
        return root
    if _SOURCE_PROJECT is not None:
        return _SOURCE_PROJECT
    # Installed wheels may run from a project subdirectory.
    cwd = Path.cwd().resolve()
    for parent in (cwd, *cwd.parents):
        if (parent / "packages/aiask-quant-core/pyproject.toml").is_file():
            return _project_directory(parent)
        if parent.name == ".aiask-local":
            return parent.parent
    raise ValueError("Set AIASK_PROJECT_ROOT to the project directory for installed AIASK commands")


def project_path(value: str | Path, *, name: str = "project path") -> Path:
    """Resolve a managed path inside the project, including existing symlinks."""
    root = project_directory()
    target = Path(value).expanduser()
    resolved = (root / target).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"{name} must remain inside the AIASK project")
    return resolved


def project_database_path(value: str | Path, *, name: str = "SQLite database") -> Path:
    """Check a database and the sibling paths SQLite may create on its behalf."""
    if str(value) == ":memory:":
        return Path(":memory:")
    database = project_path(value, name=name)
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(f"{database}{suffix}")
        if sidecar.is_symlink():
            project_path(sidecar, name=f"{name} {suffix}")
    return database


def configured_path(name: str, default: str | Path) -> Path:
    value = os.getenv(name, "").strip()
    # A test may temporarily clear the entire environment. Keep writes in its
    # sandbox even when HOME and all the explicit test overrides disappear.
    if not value and not os.getenv("AIASK_TEST_HERMETIC_HOME"):
        test_home = getattr(sys.modules.get("aiask_hermetic_test_session"), "test_home", None)
        if test_home and name in {"AIASK_RUNTIME_HOME", "AIASK_AGENT_HOME"}:
            subdir = ".aiask" if name == "AIASK_RUNTIME_HOME" else ".aiask-agent"
            value = str(Path(test_home) / subdir)
    return project_path(value or default, name=name)


def runtime_home_with_source() -> tuple[Path, str]:
    source = "AIASK_RUNTIME_HOME" if os.getenv("AIASK_RUNTIME_HOME", "").strip() else "project"
    return configured_path("AIASK_RUNTIME_HOME", ".aiask-local/runtime"), source


def runtime_home() -> Path:
    return runtime_home_with_source()[0]


def runtime_path(*parts: str) -> Path:
    return project_path(runtime_home().joinpath(*parts), name="AIASK_RUNTIME_HOME")


def runtime_temp_dir() -> Path:
    directory = runtime_path("tmp")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def runtime_db_path(filename: str) -> Path:
    return project_database_path(runtime_path("data", "db", filename))


def resolve_sqlite_path_with_source(
    filename: str = "akshare_mcp.sqlite3",
) -> tuple[Path, str]:
    primary = os.getenv("AIASK_SQLITE_PATH", "").strip()
    alternate = os.getenv("AKSHARE_MCP_SQLITE_PATH", "").strip()
    if primary:
        path = project_database_path(primary, name="AIASK_SQLITE_PATH")
        if alternate and path != project_path(alternate, name="AKSHARE_MCP_SQLITE_PATH"):
            logger.warning("AIASK_SQLITE_PATH and AKSHARE_MCP_SQLITE_PATH differ; using AIASK_SQLITE_PATH")
        return path, "AIASK_SQLITE_PATH"
    if alternate:
        return project_database_path(alternate, name="AKSHARE_MCP_SQLITE_PATH"), "AKSHARE_MCP_SQLITE_PATH"
    return runtime_db_path(filename), "AIASK_RUNTIME_HOME"


def resolve_sqlite_path(filename: str = "akshare_mcp.sqlite3") -> Path:
    return resolve_sqlite_path_with_source(filename)[0]


def resolve_task_board_path_with_source() -> tuple[Path, str]:
    key = "STRATEGY_FACTORY_TASK_BOARD_PATH"
    if os.getenv(key, "").strip():
        return project_database_path(configured_path(key, ""), name=key), key
    return runtime_db_path("strategy_factory_task_board.sqlite3"), "AIASK_RUNTIME_HOME"


def resolve_task_board_path() -> Path:
    return resolve_task_board_path_with_source()[0]


def legacy_task_board_path() -> Path:
    """Only the old migration reader may inspect a pre-project board."""
    return (Path.home() / ".aiask" / "strategy_factory_task_board.sqlite3").resolve()


__all__ = [
    "checkout_sources", "is_checkout_source", "select_pythonpath",
    "configured_path", "project_database_path", "project_directory", "project_path",
    "resolve_sqlite_path", "resolve_sqlite_path_with_source",
    "resolve_task_board_path", "resolve_task_board_path_with_source",
    "legacy_task_board_path", "runtime_db_path", "runtime_home",
    "runtime_home_with_source", "runtime_path", "runtime_temp_dir",
]

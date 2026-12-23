"""Project-managed storage has one root, even when launched from a different cwd."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from aiask_quant_core import runtime_paths as paths


ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture()
def project(tmp_path, monkeypatch):
    root = tmp_path / "研究项目"
    root.mkdir()
    for key in (
        "AIASK_RUNTIME_HOME", "AIASK_AGENT_HOME", "AIASK_SQLITE_PATH",
        "AKSHARE_MCP_SQLITE_PATH", "STRATEGY_FACTORY_TASK_BOARD_PATH",
        "AIASK_AGENT_STATE_DB", "AIASK_AGENT_QUANT_RESEARCH_DB", "AIASK_AGENT_INTENT_DB",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "windows"))
    monkeypatch.chdir(tmp_path)
    return root


def test_source_script_and_package_agree_without_writing(project):
    spec = importlib.util.spec_from_file_location("checked_launch", ROOT / "scripts/_integration_paths.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    expected = project / ".aiask-local/runtime"
    assert paths.runtime_home() == launcher.runtime_home() == expected
    assert paths.resolve_sqlite_path() == launcher.default_sqlite_path() == expected / "data/db/akshare_mcp.sqlite3"
    assert paths.resolve_task_board_path() == launcher.default_task_board_path() == expected / "data/db/strategy_factory_task_board.sqlite3"
    assert not expected.exists()


@pytest.mark.parametrize(("key", "resolver"), [
    ("AIASK_RUNTIME_HOME", paths.runtime_home),
    ("AIASK_SQLITE_PATH", paths.resolve_sqlite_path),
    ("AKSHARE_MCP_SQLITE_PATH", paths.resolve_sqlite_path),
    ("STRATEGY_FACTORY_TASK_BOARD_PATH", paths.resolve_task_board_path),
])
def test_override_is_project_relative_and_escape_is_rejected(project, monkeypatch, key, resolver):
    monkeypatch.setenv(key, "data/name")
    assert resolver() == project / "data/name"
    monkeypatch.setenv(key, str(project.parent / "not-here"))
    with pytest.raises(ValueError, match=key):
        resolver()
    monkeypatch.setenv(key, "../not-here")
    with pytest.raises(ValueError, match=key):
        resolver()
    (project / "alias").symlink_to(project.parent, target_is_directory=True)
    monkeypatch.setenv(key, "alias/escape")
    with pytest.raises(ValueError, match=key):
        resolver()


def test_project_local_state_directory_cannot_be_a_link_to_another_volume(project):
    (project / ".aiask-local").symlink_to(project.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        paths.resolve_sqlite_path()


def test_project_root_discovery_is_independent_of_cwd(project, monkeypatch):
    monkeypatch.delenv("AIASK_PROJECT_ROOT", raising=False)
    base = ROOT.parent.parent if ROOT.parent.name == ".worktrees" else ROOT
    assert paths.runtime_home() == base / ".aiask-local/runtime"


def test_hermetic_session_is_created_in_project_and_blocks_real_state():
    import os
    import sqlite3
    from aiask_quant_core.testing import hermetic

    base = ROOT.parent.parent if ROOT.parent.name == ".worktrees" else ROOT
    private = base / ".aiask-local"
    assert Path(os.environ["AIASK_TEST_HERMETIC_HOME"]).is_relative_to(private / "tmp")
    try:
        for directory in ("agent", "runtime"):
            with pytest.raises(RuntimeError, match="hermetic"):
                sqlite3.connect(private / directory / "do-not-open" / "absent.sqlite3")
    finally:
        hermetic.clear_refusals()


def test_clearing_environment_keeps_isolation(monkeypatch):
    import os
    from unittest.mock import patch

    home = Path(os.environ["AIASK_TEST_HERMETIC_HOME"])
    with patch.dict(os.environ, {}, clear=True):
        assert paths.runtime_home().is_relative_to(home)
        assert paths.runtime_temp_dir().is_relative_to(home)
        assert paths.configured_path("AIASK_AGENT_HOME", ".aiask-local/agent").is_relative_to(home)


def test_shell_and_python_launchers_select_the_same_paths(project):
    import os
    import subprocess
    import sys

    script = ROOT / "scripts/project_runtime.sh"
    # The shell preflight uses a checked-out directory for its stdlib helper.
    env = {**os.environ, "AIASK_PROJECT_ROOT": str(ROOT), "AIASK_RUNTIME_HOME": str(project),
           "AIASK_FACTORY_PYTHON": sys.executable}
    probe = 'source "$1" && printf "%s\\n" "$AIASK_RUNTIME_HOME" "$TMPDIR" "$AIASK_SQLITE_PATH"'
    result = subprocess.run(["/bin/bash", "-c", probe, "probe", str(script)], env=env,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(project), str(project / "tmp"), str(project / "data/db/akshare_mcp.sqlite3")]
    env["AIASK_RUNTIME_HOME"] = "/outside-this-project/invalid-state"
    refused = subprocess.run(["/bin/bash", "-c", probe, "probe", str(script)], env=env,
                             capture_output=True, text=True, timeout=15)
    assert refused.returncode != 0 and "AIASK_RUNTIME_HOME" in refused.stderr


@pytest.mark.asyncio
async def test_explicit_database_path_uses_project_and_preserves_memory(project):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    adapter = SQLiteAdapter("db/resolved.sqlite")
    try:
        await adapter.initialize()
        assert adapter.path == project / "db/resolved.sqlite"
        assert adapter.path.is_file()
        assert not (project.parent / "db/resolved.sqlite").exists()
    finally:
        await adapter.close()
    memory = SQLiteAdapter(":memory:")
    try:
        await memory.initialize()
        assert memory.connection.execute("PRAGMA database_list").fetchone()[2] == ""
        assert not (project / ":memory:").exists()
    finally:
        await memory.close()


@pytest.mark.parametrize("suffix", ["", "-journal", "-shm", "-wal"])
def test_adapter_rejects_links_to_external_database_files_before_opening(project, suffix):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    database = project / "store.sqlite"
    destination = project.parent / "outside"
    Path(str(database) + suffix).symlink_to(destination)
    with pytest.raises(ValueError, match="project"):
        SQLiteAdapter(database)
    assert not destination.exists()


@pytest.mark.asyncio
async def test_database_link_created_after_construction_is_rechecked(project):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    adapter = SQLiteAdapter(project / "folder" / "file.db")
    (project / "folder").symlink_to(project.parent, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="project"):
            await adapter.initialize()
    finally:
        await adapter.close()
    assert not (project.parent / "file.db").exists()

"""Installed entrypoints must not depend on an unrelated source checkout."""
import importlib.util
import sys
from pathlib import Path

import pytest

from aiask_quant_core.testing import checkout_root

ROOT = checkout_root(__file__)


def test_mcp_interpreter_handoff_reexecutes_the_same_wrapper(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("refactor_mcp_launcher", ROOT / "scripts/run_mcp_stdio.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    python = tmp_path / "python"
    python.touch()
    monkeypatch.setattr(module, "ensure_runtime_dirs", lambda: None)
    monkeypatch.setattr(module, "resolve_python_interpreter", lambda: (python, "test"))
    monkeypatch.setattr(sys, "argv", [str(ROOT / "scripts/run_mcp_stdio.py"), "example.server", "--profile", "test"])
    captured = []

    def execv(executable, argv):
        captured.append((executable, argv))
        raise SystemExit(0)

    monkeypatch.setattr(module.os, "execv", execv)
    with pytest.raises(SystemExit):
        module.main()
    assert captured == [(str(python), [str(python), str(ROOT / "scripts/run_mcp_stdio.py"), "example.server", "--profile", "test"])]


def test_reference_host_defaults_use_installed_resources(monkeypatch, tmp_path):
    monkeypatch.delenv("AIASK_PROJECT_ROOT", raising=False)
    from aiask_reference_host.host import ReferenceHost
    from aiask_skills import bundle_path

    host = ReferenceHost(state_dir=tmp_path / "state")
    assert host.skills_dir == bundle_path()
    assert len(host.default_skill_bundle().skills) >= 19
    assert host.default_mcp_manifest().command == (sys.executable, "-m", "strategy_factory.mcp_server")
    assert "AIASK_PROJECT_ROOT" not in host.default_mcp_manifest().env


def test_reference_host_has_one_implementation():
    from aiask_agent.reference_host import ReferenceHost as legacy
    from aiask_reference_host.host import ReferenceHost as canonical

    assert legacy is canonical


def test_source_runner_child_keeps_parent_source_without_caller_pythonpath(tmp_path, monkeypatch):
    import subprocess
    from aiask_agent import factory_cli

    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(ROOT))
    env = factory_cli._child_env()
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "import strategy_factory;print(strategy_factory.__file__)"],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert Path(proc.stdout.strip()).resolve().is_relative_to((ROOT / "packages/strategy-factory/src").resolve())


def test_mcp_launcher_only_selects_source_for_an_explicit_project(tmp_path, monkeypatch):
    import os
    import runpy

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("test_launcher", ROOT / "scripts/run_mcp_stdio.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ensure_runtime_dirs", lambda: None)
    monkeypatch.setattr(module, "resolve_python_interpreter", lambda: (Path(sys.executable), "test"))
    monkeypatch.setattr(sys, "argv", ["run_mcp_stdio.py", "example.server"])
    monkeypatch.setattr(sys, "path", [str(tmp_path)])
    monkeypatch.delenv("AIASK_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    captured = []
    monkeypatch.setattr(runpy, "run_module", lambda *args, **kwargs: captured.append((list(sys.path), dict(os.environ))))
    module.main()
    paths, env = captured.pop()
    assert paths == [str(tmp_path)] and "AIASK_PROJECT_ROOT" not in env and "PYTHONPATH" not in env
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(ROOT))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["run_mcp_stdio.py", "example.server"])
    module.main()
    paths, env = captured.pop()
    roots = [str(path) for path in sorted(ROOT.glob("packages/*/src"))]
    assert len(roots) == 8
    assert set(paths[:8]) == set(roots)
    assert env["PYTHONPATH"].split(os.pathsep) == [*paths[:8], str(tmp_path)]


def test_installed_runner_does_not_export_parent_editables(monkeypatch):
    from strategy_factory.api.runner_commands import runner_environment

    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("AIASK_PROJECT_ROOT", raising=False)
    assert "PYTHONPATH" not in runner_environment()
    monkeypatch.setenv("PYTHONPATH", "caller-choice")
    assert runner_environment()["PYTHONPATH"] == "caller-choice"


def test_installed_child_ignores_sources_even_when_state_root_is_a_checkout(monkeypatch, tmp_path):
    import os
    from strategy_factory.api import runner_commands

    # A wheel can live under the project's .aiask-local/envs directory.
    installed = tmp_path / "site-packages/strategy_factory/api/runner_commands.py"
    monkeypatch.setattr(runner_commands, "__file__", str(installed))
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(ROOT))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(ROOT / "packages/agent/src"), "unrelated"]))
    env = runner_commands.runner_environment()
    assert env["AIASK_PROJECT_ROOT"] == str(ROOT)
    assert env["PYTHONPATH"] == "unrelated"


def test_source_child_rejects_mismatched_factory_checkout(monkeypatch, tmp_path):
    from strategy_factory.api.runner_commands import runner_environment

    other = tmp_path / "different tree/packages/strategy-factory"
    module = other / "src/strategy_factory/api/runner_commands.py"
    module.parent.mkdir(parents=True)
    module.touch()
    (other / "pyproject.toml").touch()
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(other.parents[1]))
    with pytest.raises(ValueError, match="different.*checkout"):
        runner_environment()


def test_explicit_checkout_selects_only_requested_package_roots(monkeypatch, tmp_path):
    import os
    from strategy_factory.api.runner_commands import runner_environment

    root = tmp_path / "selected"
    source = root / "packages/strategy-factory/src"
    source.mkdir(parents=True)
    (source.parent / "pyproject.toml").touch()
    legacy = ROOT / "packages/strategy-factory/src"
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(legacy), "unrelated"]))
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    env = runner_environment()
    assert env["PYTHONPATH"].split(os.pathsep) == [str(source), "unrelated"]


def test_partial_checkout_removes_other_package_paths_and_aliases(tmp_path, monkeypatch):
    import os
    import subprocess
    from strategy_factory.api.runner_commands import runner_environment

    chosen = tmp_path / "源码 with space"
    src = chosen / "packages/strategy-factory/src"
    src.mkdir(parents=True)
    (src.parent / "pyproject.toml").touch()
    (src / "marker.py").write_text("TREE = 'selected'")
    stale = tmp_path / "previous/packages/agent/src"
    stale.mkdir(parents=True)
    (stale / "marker.py").write_text("TREE = 'wrong'")
    (stale / "only_previous.py").touch()
    alias = tmp_path / "link"
    alias.symlink_to(stale, target_is_directory=True)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(chosen))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, (alias, stale, src))))
    env = runner_environment()
    assert env["PYTHONPATH"] == str(src)
    child = subprocess.run([sys.executable, "-BS", "-c",
                            "import marker,importlib.util;print(marker.TREE,importlib.util.find_spec('only_previous'))"],
                           cwd=tmp_path, env=env, text=True, capture_output=True, timeout=15, check=True)
    assert child.stdout.strip() == "selected None"
    injected = chosen / "packages/agent"
    injected.mkdir()
    (injected / "pyproject.toml").touch()
    (injected / "src").symlink_to(stale, target_is_directory=True)
    with pytest.raises(ValueError, match="checkout"):
        runner_environment()


def test_agent_and_reference_storage_stay_inside_selected_project(tmp_path, monkeypatch):
    from aiask_agent import paths
    from aiask_agent.mcp_client import default_mcp_config_path, default_mcp_token_dir
    from aiask_reference_host.host import ReferenceHost

    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(tmp_path))
    for name in ("AIASK_RUNTIME_HOME", "AIASK_AGENT_HOME", "AIASK_AGENT_MCP_CONFIG", "AIASK_AGENT_MCP_TOKEN_DIR"):
        monkeypatch.delenv(name, raising=False)
    base = tmp_path / ".aiask-local/agent"
    assert paths.default_state_db_path() == base / "state.sqlite3"
    assert paths.default_intent_db_path() == base / "action_intents.sqlite3"
    assert paths.default_quant_research_db_path() == base / "quant_research.sqlite3"
    assert default_mcp_config_path() == base / "mcp_servers.json"
    assert default_mcp_token_dir() == base / "mcp-tokens"
    assert ReferenceHost().state_dir == tmp_path / ".aiask-local/runtime/reference-host"
    assert not base.exists()
    for key, resolve in (
        ("AIASK_AGENT_HOME", paths.aiask_agent_home), ("AIASK_AGENT_INTENT_DB", paths.default_intent_db_path),
        ("AIASK_AGENT_STATE_DB", paths.default_state_db_path), ("AIASK_AGENT_MCP_CONFIG", default_mcp_config_path),
        ("AIASK_AGENT_MCP_TOKEN_DIR", default_mcp_token_dir),
    ):
        monkeypatch.setenv(key, "../external")
        with pytest.raises(ValueError, match=key):
            resolve()
        monkeypatch.delenv(key)

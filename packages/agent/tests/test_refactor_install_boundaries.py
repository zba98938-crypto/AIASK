"""Installed entrypoints must not depend on an unrelated source checkout."""
import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]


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

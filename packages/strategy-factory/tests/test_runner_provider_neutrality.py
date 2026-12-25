"""Formal runner modules work with any installed data provider or none."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


AIASK_ROOT = Path(__file__).resolve().parents[3]
FACTORIES = AIASK_ROOT / "packages/strategy-factory/src/strategy_factory/cli"
BOOTSTRAP = AIASK_ROOT / "packages/strategy-factory/src/strategy_factory/cli/_bootstrap.py"

#: The five runners the supervisors and the CLI launch.
RUNNERS = (
    "run_strategy_factory.py",
    "run_factor_mining_factory.py",
    "run_incubation_factory.py",
    "run_market_event_ingest.py",
    "run_signal_tracker.py",
)



# --- the shared bootstrap ------------------------------------------------------


def test_the_shared_bootstrap_exists() -> None:
    assert BOOTSTRAP.is_file(), (
        "runners need a shared, provider-neutral bootstrap; without it each one "
        "re-invents provider discovery"
    )


def test_the_bootstrap_names_no_single_provider_as_required(monkeypatch) -> None:
    """It may *know* provider names; it must not depend on one being present."""
    from strategy_factory.cli import _bootstrap

    calls = []

    def import_fake(path):
        calls.append(path)
        if path == "akshare_mcp.env_loader":
            raise ImportError(path)
        from types import SimpleNamespace
        return SimpleNamespace(load_env=lambda **kwargs: calls.append(kwargs))

    monkeypatch.setattr(_bootstrap, "import_module", import_fake)
    result = _bootstrap.load_provider_env(override=True)
    assert result["loaded"] is True
    assert result["provider"] == "data-mcp"
    assert calls == ["akshare_mcp.env_loader", "aiask_data_mcp.env_loader", {"override": True}]


def test_the_bootstrap_reports_when_no_provider_is_installed(monkeypatch):
    from strategy_factory.cli import _bootstrap

    def absent(name):
        raise ImportError(name)

    monkeypatch.setattr(_bootstrap, "import_module", absent)
    assert _bootstrap.load_provider_env() == {
        "loaded": False, "provider": None, "reason": "no_data_provider_installed"
    }


@pytest.mark.parametrize("runner", RUNNERS)
def test_runner_import_is_provider_neutral_and_does_not_select_sources(runner):
    code = """
import importlib, sys
class BlockProvider:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('akshare_mcp', 'aiask_data_mcp'):
            raise AssertionError(fullname)
sys.meta_path.insert(0, BlockProvider())
sys.path[:0] = sys.argv[2:]
original = list(sys.path)
module = importlib.import_module(sys.argv[1])
assert callable(module.main)
assert sys.path == original
"""
    result = subprocess.run(
        [sys.executable, "-IB", "-c", code, f"strategy_factory.cli.{Path(runner).stem}",
         *(str(AIASK_ROOT / "packages" / name / "src") for name in ("aiask-quant-core", "strategy-factory"))],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("runner", RUNNERS)
def test_runner_enters_shared_preflight_before_any_work(runner, monkeypatch):
    from importlib import import_module
    from strategy_factory.cli import _bootstrap

    module = import_module(f"strategy_factory.cli.{Path(runner).stem}")

    def stop():
        raise SystemExit("preflight reached")

    monkeypatch.setattr(_bootstrap, "require_runtime", stop)
    if hasattr(module, "require_runtime"):
        assert module.require_runtime.__module__ == "strategy_factory.runtime_bootstrap"
        monkeypatch.setattr(module, "require_runtime", stop)
    for attr in ("configure_stdio_utf8", "_configure_stdio_utf8"):
        if hasattr(module, attr):
            monkeypatch.setattr(module, attr, lambda: None)
    with pytest.raises(SystemExit, match="preflight reached"):
        module.main([])


@pytest.mark.parametrize("runner", RUNNERS)
def test_runner_still_starts(runner: str) -> None:
    """A neutral bootstrap must not break the entry point."""
    completed = subprocess.run(
        [sys.executable, "-m", f"strategy_factory.cli.{Path(runner).stem}", "--help"],
        capture_output=True,
        text=True,
        timeout=180,
        env={
            "PATH": "/usr/bin:/bin",
            "AIASK_PROJECT_ROOT": str(AIASK_ROOT),
            "PYTHONPATH": os.pathsep.join(
                str(AIASK_ROOT / "packages" / package / "src")
                for package in ("aiask-quant-core", "strategy-factory", "akshare-mcp")
            ),
        },
    )

    assert completed.returncode == 0, f"{runner} --help failed:\n{completed.stderr[-1500:]}"
    assert "usage" in completed.stdout.lower()


# --- behaviour with no provider ----------------------------------------------


def test_bootstrap_degrades_when_every_provider_is_absent() -> None:
    """The honest outcome is "no provider", not a crash."""
    code = (
        "import importlib.abc, json, sys\n"
        "class B(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if str(fullname).split('.')[0] in ('akshare_mcp', 'aiask_data_mcp'):\n"
        "            raise ModuleNotFoundError('blocked', name=fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, B())\n"
        f"sys.path.insert(0, {str(AIASK_ROOT / 'scripts')!r})\n"
        "from _integration_paths import inject_source_paths, aiask_root\n"
        "inject_source_paths(aiask_root())\n"
        "from strategy_factory.cli._bootstrap import load_provider_env\n"
        "import os, pathlib\n"
        "paths = {'injected':[pathlib.Path(p).parent.name for p in os.environ['PYTHONPATH'].split(os.pathsep)]}\n"
        "env = load_provider_env()\n"
        "print(json.dumps({'env': env, 'injected': paths['injected']}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr

    import json

    payload = json.loads(completed.stdout.strip().splitlines()[-1])

    assert payload["env"]["loaded"] is False
    assert payload["env"]["provider"] is None
    assert payload["env"]["reason"] == "no_data_provider_installed"
    # Core packages are still injected; only the provider is missing.
    assert "strategy-factory" in payload["injected"]


def test_bootstrap_prefers_a_present_provider() -> None:
    code = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(FACTORIES)!r})\n"
        + "".join(
            f"sys.path.insert(0, {str(AIASK_ROOT / 'packages' / package / 'src')!r})\n"
            for package in ("aiask-quant-core", "strategy-factory", "akshare-mcp")
        )
        + "from strategy_factory.cli._bootstrap import load_provider_env\n"
        "print(json.dumps(load_provider_env()))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr

    import json

    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["loaded"] is True
    assert payload["provider"] is not None

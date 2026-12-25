"""Exercise delivery entrypoints outside the checkout without running a factory."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
RUNNERS = (
    "run_strategy_factory",
    "run_factor_mining_factory",
    "run_incubation_factory",
    "run_market_event_ingest",
)


def _launch(tmp_path, *args):
    env = os.environ.copy()
    env.update(
        HOME=str(tmp_path), AIASK_RUNTIME_HOME=str(tmp_path / "runtime"),
        AIASK_SQLITE_PATH=str(tmp_path / "test.sqlite3"),
        AKSHARE_MCP_SQLITE_PATH=str(tmp_path / "test.sqlite3"),
        AIASK_LOAD_PROJECT_ENV="0", AIASK_AGENT_LOAD_PROJECT_ENV="0",
        AIASK_VENV_PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=os.pathsep.join(str(path) for path in sorted(ROOT.glob("packages/*/src"))),
    )
    env.pop("AIASK_PROJECT_ROOT", None)
    return subprocess.run(
        [sys.executable, "-B", *args], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=30,
    )


def test_supervisor_plans_the_same_four_modules_from_any_directory(tmp_path):
    result = _launch(
        tmp_path, "-m", "strategy_factory.cli.supervisor", "--dry-run", "--python", sys.executable,
        "--strategy-interval", "417", "--strategy-codes", "600519",
        "--incubation-interval", "900", "--factor-generations", "0",
    )
    assert result.returncode == 0, result.stderr
    plans = [line for line in result.stdout.splitlines() if " -m " in line]
    assert len(plans) == 4
    for plan, name in zip(plans, RUNNERS, strict=True):
        assert f"-m strategy_factory.cli.{name}" in plan
    assert "--interval 417 --codes 600519" in plans[0]
    assert "--generations 0" in plans[1]
    assert "--daemon --run-time 18:30 --interval 900" in plans[2]
    assert not (tmp_path / "runtime/run/four_runtime_supervisor.lock").exists()


def test_manual_incubation_runs_only_the_manual_cycle(monkeypatch):
    from strategy_factory.cli import run_incubation_factory as cli

    calls = []
    monkeypatch.setattr(cli, "configure_stdio_utf8", lambda: None)
    monkeypatch.setattr(cli, "run_manual_once", lambda: calls.append("manual"))
    monkeypatch.setattr(cli, "bootstrap_runtime", lambda: pytest.fail("entered normal runtime"))
    assert cli.main(["--manual-once"]) == 0
    for option in ("--daemon", "--dry-run", "--status", "--json"):
        with pytest.raises(SystemExit) as exc:
            cli.main([option, "--manual-once"])
        assert exc.value.code == 2
    assert calls == ["manual"]


def test_supervisor_log_dir_keeps_existing_legacy_history(tmp_path, monkeypatch):
    from strategy_factory.cli import supervisor

    monkeypatch.setenv("AIASK_RUNTIME_HOME", str(tmp_path))
    assert Path(supervisor.parse_args([]).log_dir) == tmp_path / "logs/four_runtime_supervisor"
    legacy = tmp_path / "logs/three_factories"
    legacy.mkdir(parents=True)
    assert Path(supervisor.parse_args([]).log_dir) == legacy


@pytest.mark.parametrize("installed", [True, False])
def test_supervisor_dotenv_cannot_reselect_child_sources(tmp_path, monkeypatch, installed):
    from strategy_factory.api import runner_commands
    from strategy_factory.cli import supervisor

    root = tmp_path / "selected"
    src = root / "packages/strategy-factory/src"
    src.mkdir(parents=True)
    (src.parent / "pyproject.toml").touch()
    stale = tmp_path / "old/packages/strategy-factory/src"
    stale.mkdir(parents=True)
    dotenv = root / ".env"
    dotenv.write_text(
        f"PYTHONPATH={stale}\nPythonPath={stale}\nAIASK_AGENT_MODEL=from-file\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(supervisor, "project_env_file", lambda: dotenv)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("AIASK_AGENT_MODEL", "from-parent")
    monkeypatch.setenv("PYTHONPATH", str(stale))
    if installed:
        module = tmp_path / "site-packages/strategy_factory/api/runner_commands.py"
        monkeypatch.setattr(runner_commands, "__file__", str(module))
    env = supervisor._child_env()
    assert env["AIASK_AGENT_MODEL"] == "from-file"
    paths = {key: value for key, value in env.items() if key.upper() == "PYTHONPATH"}
    assert paths == ({} if installed else {"PYTHONPATH": str(src.resolve())})


@pytest.mark.parametrize(("limit", "expected_count"), [(1, 1), (5000, 2)])
def test_strategy_dry_run_reads_only_temporary_universe(tmp_path, limit, expected_count):
    with sqlite3.connect(tmp_path / "test.sqlite3") as db:
        db.execute("CREATE TABLE stocks(stock_code TEXT)")
        db.executemany("INSERT INTO stocks VALUES (?)", [("600519",), ("000001",)])
    result = _launch(
        tmp_path, "-m", "strategy_factory.cli.run_strategy_factory", "--once", "--dry-run",
        "--json", "--dispatch-default-universe", "--dispatch-default-universe-limit", str(limit),
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "dry_run"
    assert Path(payload["db_path"]) == (tmp_path / "test.sqlite3").resolve()
    assert payload["target_code_count"] == expected_count
    assert payload["live_trading_enabled"] == payload["broker_allow_write"] == "0"


def test_supervisor_rejects_empty_selection_outside_checkout(tmp_path):
    result = _launch(
        tmp_path, "-m", "strategy_factory.cli.supervisor", "--dry-run",
        "--python", sys.executable, "--no-strategy", "--no-factor",
        "--no-incubation", "--no-event-ingest",
    )
    assert result.returncode == 2
    assert "No factory selected" in result.stderr

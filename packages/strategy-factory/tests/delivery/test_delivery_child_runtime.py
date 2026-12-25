"""A legacy CLI, module child and status reader agree on source and state."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from aiask_quant_core.testing import checkout_root

ROOT = checkout_root(__file__)


@pytest.mark.parametrize("problem", [
    {"status": "partial"}, {"error": "aborted"}, {"phase_failures": [{"phase": "accelerator"}]},
    {"status": "unexpected"}, {"success": False},
    {"phase_results": {"A": {"status": "failed"}}}, {"timeout": True},
])
def test_architecture_probe_rejects_unhealthy_cycles(problem):
    import runpy

    check = runpy.run_path(str(ROOT / "scripts/testing/check_factory_architecture.py"))["_assert_runtime_result"]
    assert check("incubation", {"status": "completed"}) == "completed"
    with pytest.raises(RuntimeError, match="incubation"):
        check("incubation", {"status": "completed", **problem})


@pytest.mark.parametrize("name", [
    "strategy_factory.cli.supervisor", "strategy_factory.cli.run_signal_tracker",
    "akshare_mcp.cli.audit_sync_core_market_data", "akshare_mcp.cli.audit_sync_factor_context_data",
    "akshare_mcp.cli.free_data_daily_sync", "akshare_mcp.cli.run_daily_market_sync",
])
def test_package_module_entrypoint_works_from_other_cwd(tmp_path, name):
    env = {**os.environ, "HOME": str(tmp_path), "AIASK_RUNTIME_HOME": str(tmp_path / "runtime"),
           "AIASK_VENV_PYTHON": sys.executable,
           "PYTHONPATH": os.pathsep.join(map(str, sorted(ROOT.glob("packages/*/src"))))}
    env.pop("AIASK_PROJECT_ROOT", None)
    proc = subprocess.run([sys.executable, "-B", "-m", name, "--help"], cwd=tmp_path,
                          env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "usage:" in proc.stdout.lower()
    assert not (tmp_path / "runtime/run").exists()


@pytest.mark.parametrize("variable", ["XDG_STATE_HOME", "LOCALAPPDATA"])
def test_sidecar_paths_follow_canonical_runtime_home(monkeypatch, tmp_path, variable):
    from strategy_factory import mcp_control
    from strategy_factory.cli import run_signal_tracker, supervisor

    for key in ("AIASK_RUNTIME_HOME", "AIASK_SIGNAL_TRACKER_STATUS_PATH", "LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(variable, str(tmp_path))
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(tmp_path))
    home = tmp_path / ".aiask-local/runtime"
    assert mcp_control._sidecar_status_path() == run_signal_tracker._status_path() == home / "run/signal_tracker.status.json"
    assert mcp_control._daily_sync_status_path() == home / "run/daily_market_sync.status.json"
    assert supervisor.runtime_home() == home


def test_tracker_close_runs_on_failure(monkeypatch):
    from aiask_quant_core.storage import sqlite
    from strategy_factory.cli import run_signal_tracker

    events = []

    async def fail(_args):
        events.append("work")
        raise RuntimeError("fake runner failed")

    async def close():
        events.append("close")

    monkeypatch.setattr(run_signal_tracker, "_run_once", fail)
    monkeypatch.setattr(sqlite, "close_db", close)
    monkeypatch.setattr(run_signal_tracker, "_bootstrap_runtime", lambda: None)
    monkeypatch.setattr(run_signal_tracker, "_configure_stdio_utf8", lambda: None)
    with pytest.raises(RuntimeError, match="fake runner"):
        run_signal_tracker.main(["--once"])
    assert events == ["work", "close"]


def test_diagnostics_see_module_runners_and_do_not_miss_the_supervisor(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(ROOT / "scripts/monitoring"))
    from diagnose_factory_health import FactoryHealthDiagnostics

    monkeypatch.setitem(sys.modules, "psutil", None)
    output = (
        " 123 /usr/bin/python -m strategy_factory.cli.supervisor\n"
        " 124 /usr/bin/python -m strategy_factory.cli.run_strategy_factory --once\n"
        " 125 /usr/bin/python -m strategy_factory.cli.run_signal_tracker --once\n"
        " 126 /usr/bin/python -m other_service\n"
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=output))
    inspector = FactoryHealthDiagnostics(db_path=str(tmp_path / "absent.db"))
    inspector.check_supervisor_processes()
    check = inspector.results["checks"][0]
    assert check["status"] == "passed"
    assert [row["pid"] for row in check["details"]["processes"]] == [123, 124, 125]


def test_compensation_probe_executes_the_packaged_gate(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/diagnostics/factories"))
    import check_p0_fixes

    monkeypatch.setenv("INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_ENABLED", "prior")
    assert check_p0_fixes.test_p0_2_quality_session_compensation_disabled()
    assert os.environ["INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_ENABLED"] == "prior"


def test_default_universe_opens_only_the_selected_sqlite_file(tmp_path, monkeypatch):
    from contextlib import closing
    import sqlite3
    from strategy_factory.cli import run_strategy_factory as runner

    selected = tmp_path / ("行情#实际?%20.sqlite3" if os.name != "nt" else "行情#实际%20.sqlite3")
    with closing(sqlite3.connect(selected)) as db, db:
        db.execute("CREATE TABLE stocks(stock_code TEXT)")
        db.execute("INSERT INTO stocks VALUES ('600009')")
    before = selected.read_bytes()
    monkeypatch.setattr(runner, "_resolve_db_path", lambda: selected)
    assert runner._load_default_universe(1) == ["600009"]
    assert list(tmp_path.iterdir()) == [selected]
    assert selected.read_bytes() == before

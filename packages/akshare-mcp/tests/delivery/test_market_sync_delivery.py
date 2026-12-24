"""Exercise packaged data commands with local providers and no external state."""

import asyncio
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aiask_quant_core.testing import checkout_root

ROOT = checkout_root(__file__)


@pytest.mark.parametrize("name", [
    "audit_sync_core_market_data", "audit_sync_factor_context_data",
    "free_data_daily_sync", "run_daily_market_sync", "run_factor_scheduler",
])
@pytest.mark.parametrize("wrapper", [True, False])
def test_commands_accept_help_outside_checkout(tmp_path, name, wrapper):
    command = [sys.executable, "-B"]
    if wrapper:
        directory = ROOT / "scripts"
        if name.startswith("run_"):
            directory /= "factories"
        command.append(str(directory / f"{name}.py"))
    else:
        command.extend(["-m", f"akshare_mcp.cli.{name}"])
    env = {**os.environ, "AIASK_RUNTIME_HOME": str(tmp_path / "runtime"),
           "AIASK_SQLITE_PATH": str(tmp_path / "market.sqlite3"),
           "AKSHARE_MCP_SQLITE_PATH": str(tmp_path / "market.sqlite3")}
    env.pop("AIASK_PROJECT_ROOT", None)
    proc = subprocess.run([*command, "--help"], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    assert "usage:" in proc.stdout
    assert not (tmp_path / "market.sqlite3").exists()
    assert not (tmp_path / "runtime/run").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "stock_key", "exit_code"), [
    ("core_market", "stock_codes", 0), ("factor_context", "codes", 1),
])
async def test_warmup_uses_service_and_does_not_redirect_mcp_stdout(
    monkeypatch, capsys, kind, stock_key, exit_code
):
    from akshare_mcp.services.market_data_sync import core_market, factor_context, handlers
    from akshare_mcp.tools.managers import _data_sync_manager_support_sync as compatibility
    from akshare_mcp.tools.managers import data_sync_manager

    service = core_market if kind == "core_market" else factor_context
    async def fake_run(args, *, emit):
        assert not getattr(args, "full", False)
        for n in range(45):
            emit(f"status {n}")
        print("other task's output")
        await asyncio.sleep(0)
        return exit_code

    monkeypatch.setattr(service, "run", fake_run)
    monkeypatch.setattr(handlers, "get_db", lambda: "db")
    monkeypatch.setattr(handlers, "_load_market_aux_status", AsyncMock(return_value={"rows": 7}))
    name = f"_sync_{kind}_now"
    entry = getattr(compatibility, name)
    assert entry is getattr(data_sync_manager, name)
    result = await entry({"codes": [" 600519 ", "000001"], "full": True})
    assert result["args"][stock_key] == "600519,000001"
    assert result["success"] == (1 - exit_code)
    assert result["failed"] == result["exit_code"] == exit_code
    assert result["errors"] == ([f"{kind}_sync exit_code=1"] if exit_code else [])
    assert result["market_aux"] == {"rows": 7}
    assert result["stdout_tail"] == [f"status {n}" for n in range(5, 45)]
    assert capsys.readouterr().out == "other task's output\n"


@pytest.mark.asyncio
async def test_runtime_warmup_dispatches_both_services_without_manager_registration(monkeypatch):
    from contextlib import asynccontextmanager
    from akshare_mcp.services.market_data_sync import handlers, run_runtime_data_warmup, scheduling

    class DB:
        @asynccontextmanager
        async def acquire(self):
            yield self

        async def execute(self, *args):
            return "OK"

        async def fetch(self, sql, *args):
            return [dict(schedule_id=f"s_{kind}", task_type=kind, schedule="daily",
                         codes=["600519"], params={}, enabled=True)
                    for kind in ("core_market", "factor_context")]

    monkeypatch.setattr(scheduling, "get_db", DB)
    core = AsyncMock(return_value={"success": 1, "failed": 0, "errors": []})
    context = AsyncMock(return_value={"success": 0, "failed": 1, "errors": ["test_failure"]})
    monkeypatch.setattr(handlers, "_sync_core_market_now", core)
    monkeypatch.setattr(handlers, "_sync_factor_context_now", context)
    result = await run_runtime_data_warmup(task_type="core_market,factor_context",
                                          force=True, bootstrap_missing=False)
    assert result["status"] == "partial"
    assert result["executed"] == 2 and result["failed"] == 1
    assert result["failed_schedule_ids"] == ["s_factor_context"]
    core.assert_awaited_once()
    context.assert_awaited_once()


def test_factor_scheduler_once_stops_and_closes(monkeypatch):
    from akshare_mcp.cli import run_factor_scheduler as cli
    from akshare_mcp.services import factor_scheduler
    from aiask_quant_core.storage import sqlite

    scheduler = SimpleNamespace(run_once=AsyncMock(return_value={"status": "success"}),
                                shutdown=AsyncMock())
    monkeypatch.setattr(factor_scheduler, "FactorScheduler", lambda: scheduler)
    close = AsyncMock()
    monkeypatch.setattr(sqlite, "close_db", close)
    assert cli.main(["--once"]) == 0
    scheduler.run_once.assert_awaited_once()
    scheduler.shutdown.assert_awaited_once()
    close.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_factor_scheduler_stops_background_task(monkeypatch):
    from akshare_mcp.cli import run_factor_scheduler as cli
    from akshare_mcp.services import factor_scheduler

    started = asyncio.Event()
    scheduler = SimpleNamespace(start=started.set, shutdown=AsyncMock(), run_time="18:00")
    monkeypatch.setattr(factor_scheduler, "FactorScheduler", lambda: scheduler)
    loop = asyncio.get_running_loop()
    installed = {}
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, fn: installed.update({sig: fn}))
    monkeypatch.setattr(loop, "remove_signal_handler", installed.pop)
    task = asyncio.create_task(cli._run())
    await asyncio.wait_for(started.wait(), timeout=1)
    assert installed
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not installed
    scheduler.shutdown.assert_awaited_once()


def test_daily_sync_daemon_catchup_releases_pid_and_lock_after_interrupt(tmp_path, monkeypatch):
    from akshare_mcp.cli import run_daily_market_sync as cli
    pid_path = tmp_path / "sync.pid"
    status = tmp_path / "sync.json"
    monkeypatch.setattr(cli, "PID_PATH", pid_path)
    monkeypatch.setattr(cli, "STATUS", status)
    calls = []

    def run_once(**kwargs):
        calls.append((pid_path.read_text().strip(), kwargs, cli._LOCK_FD))
        return {"status": "completed"}

    def interrupt(seconds):
        assert json.loads(status.read_text())["status"] == "waiting"
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_once", run_once)
    monkeypatch.setattr(cli.time, "sleep", interrupt)
    assert cli.main(["--daemon", "--catch-up", "--timeout", "7", "--limit", "3"]) == 0
    assert calls[0][:2] == (str(os.getpid()), {"timeout_seconds": 7, "limit": 3})
    assert calls[0][2] is not None
    assert not pid_path.exists() and cli._LOCK_FD is None
    assert json.loads(status.read_text())["status"] == "stopped"
    assert cli.main(["--once"]) == 0
    assert len(calls) == 2

"""Fixed-interval incubation is wired through the real CLI and supervisor."""

import argparse
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [0, 900])
async def test_cli_daemon_forwards_interval_to_canonical_runtime(monkeypatch, interval):
    from strategy_factory.cli import run_incubation_factory as module
    run_daemon = AsyncMock()
    monkeypatch.setattr(module, "_build_runtime", lambda args: SimpleNamespace(run_daemon=run_daemon))
    await module._run_daemon(argparse.Namespace(run_time="18:30", dry_run=False, interval=interval))
    run_daemon.assert_awaited_once_with(interval_sec=interval)


def test_real_cli_parses_interval_mode(monkeypatch):
    from strategy_factory.cli import run_incubation_factory as module
    run_daemon = AsyncMock()
    monkeypatch.setattr(module, "_run_daemon", run_daemon)
    monkeypatch.setattr(module, "ensure_runtime_dirs", lambda: None)
    monkeypatch.setattr(module, "_load_project_env", lambda: None)
    monkeypatch.setattr(module, "_setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["run_incubation_factory.py", "--daemon", "--interval", "900"])
    assert module.main() == 0
    assert run_daemon.await_args.args[0].interval == 900


@pytest.mark.parametrize("interval", [0, 900])
def test_supervisor_forwards_interval_without_duplicate_catchup(interval):
    from strategy_factory.cli import supervisor as module
    args = module.parse_args(["--python", sys.executable, "--incubation-interval", str(interval)])
    spec = next(row for row in module._build_specs(args, {}) if row.name == "incubation_factory")
    if interval:
        index = spec.command.index("--interval")
        assert spec.command[index + 1] == str(interval)
        assert not module._should_run_incubation_catchup(args)
    else:
        assert "--interval" not in spec.command
        assert module._should_run_incubation_catchup(args)


def test_supervisor_rejects_negative_interval():
    from strategy_factory.cli import supervisor as module
    with pytest.raises(SystemExit) as exc:
        module.parse_args(["--incubation-interval", "-1"])
    assert exc.value.code == 2


def test_cli_rejects_negative_interval_before_runtime_setup(monkeypatch):
    from strategy_factory.cli import run_incubation_factory as module
    monkeypatch.setattr(sys, "argv", ["run_incubation_factory.py", "--daemon", "--interval", "-1"])
    def setup_must_not_run():
        raise AssertionError("invalid CLI must fail before runtime setup")
    monkeypatch.setattr(module, "ensure_runtime_dirs", setup_must_not_run)
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2

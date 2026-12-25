"""The legacy HTTP server has no ASGI lifespan to boot the factory for it."""

from __future__ import annotations

import subprocess
import sys
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from aiask_agent.intents import IntentExecutor
from aiask_agent.server import build_server
from aiask_quant_core.testing import checkout_root
from strategy_factory.api.runner_commands import runner_environment


def test_fresh_legacy_server_has_factory_schema_and_repository_before_bind(tmp_path, monkeypatch):
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(checkout_root(__file__)))
    monkeypatch.delenv("AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR", raising=False)
    script = """
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

from aiask_agent.intents import IntentExecutor
from aiask_agent.server import build_server
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from aiask_quant_core.storage.sqlite.repository import repository_provider
from aiask_quant_core.storage.sqlite.schema_providers import get_schema_initializer
from strategy_factory.runtime import runtime_services_ready
import akshare_mcp.storage

assert get_schema_initializer("strategy_runtime") is None
assert repository_provider() is None
assert not runtime_services_ready()

def check_at_bind(server, address, handler):
    assert get_schema_initializer("strategy_runtime") is not None, "missing factory schema"
    assert repository_provider() is not None, "missing factory repository"
    assert runtime_services_ready(), "missing factory providers"
    assert callable(SQLiteAdapter(":memory:").summarize_strategy_trade_predictions)

ThreadingHTTPServer.__init__ = check_at_bind
ThreadingHTTPServer.server_close = lambda server: None
with build_server(runtime=SimpleNamespace(close=lambda: None), intent_executor=IntentExecutor(object())):
    pass
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script], env=runner_environment(), cwd=tmp_path,
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("failure", ["configure", "bind"])
def test_legacy_startup_failure_closes_resources_once(monkeypatch, failure):
    events = []
    runtime = SimpleNamespace(close=lambda: events.append("closed"))

    def fail_bind(server, address, handler):
        events.append("bind")
        server.server_close()  # HTTPServer closes itself when bind fails.
        raise OSError("cannot bind")

    monkeypatch.setattr(ThreadingHTTPServer, "__init__", fail_bind)
    monkeypatch.setattr(ThreadingHTTPServer, "server_close", lambda self: None)
    if failure == "configure":
        monkeypatch.setenv("AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR", "bad-path")
        with pytest.raises(ValueError, match="runtime configurator"):
            build_server(runtime=runtime, intent_executor=IntentExecutor(object()))
        assert events == ["closed"]
    else:
        monkeypatch.delenv("AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR", raising=False)
        with pytest.raises(OSError, match="cannot bind"):
            build_server(runtime=runtime, intent_executor=IntentExecutor(object()))
        assert events == ["bind", "closed"]

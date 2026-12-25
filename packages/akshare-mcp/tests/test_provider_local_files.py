"""A provider client must not save a copy of its configuration in the user's home."""
from __future__ import annotations

import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

from akshare_mcp import data_source, date_utils

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def test_tqcenter_initialization_uses_only_selected_sdk_without_polluting_path(tmp_path, monkeypatch):
    from akshare_mcp.data_source.tdx_tqcenter import _core

    original = list(sys.path)
    monkeypatch.setenv("TDX_PYPLUGINS_PATH", str(tmp_path))
    monkeypatch.setenv("TDX_TQCENTER_REQUIRED", "1")
    monkeypatch.setitem(sys.modules, "tqcenter", SimpleNamespace(tq=None))
    monkeypatch.setattr(_core, "_tq", None)
    monkeypatch.setattr(_core, "_tq_initialized", False)
    with pytest.raises(FileNotFoundError):
        _core.get_tq()
    assert sys.path == original
    _core.reset_tq()
    sdk = tmp_path / "tqcenter.py"
    sdk.write_text("class TQ:\n    def initialize(self, source): self.source = source\ntq = TQ()\n")
    assert _core.get_tq().source == str(sdk)
    assert sys.modules["tqcenter"].tq is None
    assert sys.path == original


@pytest.fixture
def provider(tmp_path, monkeypatch):
    import pandas as pd

    project = tmp_path / "小项目"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(project))
    monkeypatch.setenv("AIASK_RUNTIME_HOME", "runtime")
    monkeypatch.setenv("AIASK_LOAD_PROJECT_ENV", "0")
    monkeypatch.setenv("TUSHARE_TOKEN", "offline-sample")
    for name in ("TUSHARE_WHITELIST_PATH", "TUSHARE_HTTP_URL", "AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    api = SimpleNamespace(
        trade_cal=lambda **kw: pd.DataFrame([{"cal_date": "20250117"}]),
        query=lambda *a, **kw: pd.DataFrame(),
    )
    clients = []

    def connect(token):
        assert token == "offline-sample"
        clients.append(token)
        return api

    def save(*args, **kwargs):
        pytest.fail("a local client must not store a global provider configuration")

    provider = SimpleNamespace(pro_api=connect, set_token=save)
    monkeypatch.setitem(sys.modules, "tushare", provider)
    return project, provider, api, clients


def test_provider_initialization_keeps_configuration_in_memory(provider, monkeypatch):
    _, sdk, api, clients = provider
    monkeypatch.setattr(data_source, "ts", sdk)
    manager = object.__new__(data_source.DataSourceManager)
    manager.tdx_local = SimpleNamespace(is_local_only=False)
    manager.tushare_token = "offline-sample"
    manager.tushare_http_url = ""
    manager.ts_pro = None
    assert manager.get_tushare_pro() is api
    assert len(clients) == 1
    monkeypatch.setattr(date_utils, "_latest_trade_date_cache", None)
    monkeypatch.setattr(date_utils, "_latest_trade_date_ts", 0)
    assert date_utils.get_latest_trading_date() == "20250117"
    assert len(clients) == 2


def test_sync_and_report_clients_share_the_explicit_configuration(provider, monkeypatch):
    from unittest.mock import patch
    import os

    _, _, api, clients = provider
    monkeypatch.setenv("TDX_LOCAL_ONLY", "0")
    scripts = SCRIPTS.parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    with patch.dict(os.environ):
        sync = runpy.run_path(str(scripts / "data/sync/_db_sync_common.py"))
        assert sync["pro"] is api
    for name in ("scan_tushare_permissions", "scan_tushare_proxy_support"):
        fn = runpy.run_path(str(SCRIPTS / f"{name}.py"))["init_pro"]
        assert fn("offline-sample", None) is api
    assert len(clients) == 3


@pytest.mark.parametrize("script", ["scan_tushare_permissions", "scan_tushare_proxy_support"])
def test_report_location_checked_before_provider_initialization(provider, monkeypatch, script):
    project, _, _, clients = provider
    outside = project.parent / "elsewhere.json"
    monkeypatch.setattr(sys, "argv", [script, "--json", str(outside)])
    with pytest.raises(ValueError, match="project"):
        runpy.run_path(str(SCRIPTS / f"{script}.py"), run_name="__main__")
    assert not clients and not outside.exists()


def test_offline_scan_and_runtime_use_the_same_private_whitelist(provider, monkeypatch):
    from akshare_mcp.tushare_whitelist import load_tushare_whitelist

    project, _, _, clients = provider
    monkeypatch.setattr(sys, "argv", ["scan", "--sleep", "0", "--json", "test/report.json"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS / "scan_tushare_proxy_support.py"), run_name="__main__")
    assert exc.value.code == 0 and len(clients) == 1
    output = project / "runtime/config/tushare_proxy_whitelist.json"
    assert output.is_file() and (project / "test/report.json").is_file()
    assert load_tushare_whitelist() == json.loads(output.read_text())
    monkeypatch.setenv("AIASK_RUNTIME_HOME", "runtime2")
    other = project / "runtime2/config/tushare_proxy_whitelist.json"
    other.parent.mkdir(parents=True)
    other.write_text('{"supported":["sample_api"]}')
    assert load_tushare_whitelist() == {"supported": ["sample_api"]}
    assert list(project.parent.iterdir()) == [project]


def test_tool_description_output_is_checked_before_reading_the_registry(provider, monkeypatch):
    project, _, _, _ = provider
    outside = project.parent / "unintended.md"
    monkeypatch.setattr(sys, "argv", ["audit", "--output", str(outside)])
    with pytest.raises(ValueError, match="project"):
        runpy.run_path(str(SCRIPTS / "generate_tool_description_audit.py"), run_name="__main__")
    assert not outside.exists()

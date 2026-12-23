"""Discovering local quote capabilities never imports a cache-writing provider."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


def test_quotes_import_does_not_load_efinance(tmp_path):
    marker = tmp_path / "imported"
    (tmp_path / "efinance.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
        encoding="utf-8",
    )
    env = {**os.environ, "AIASK_RUNTIME_HOME": str(tmp_path / "runtime")}
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), *sys.path])
    proc = subprocess.run(
        [sys.executable, "-B", "-c", "from akshare_mcp.data_source import quotes"],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=45,
    )
    assert proc.returncode == 0, proc.stderr
    assert not marker.exists()


def test_legacy_provider_can_use_project_install_but_never_an_external_cache(tmp_path, monkeypatch):
    from akshare_mcp.data_source import quotes

    root = tmp_path / "project"
    package = root / "lib/efinance"
    package.mkdir(parents=True)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.syspath_prepend(str(package.parent))
    monkeypatch.delitem(sys.modules, "efinance", raising=False)
    (package / "__init__.py").write_text("source = 'example'\n", encoding="utf-8")
    (package / "data").symlink_to(tmp_path, target_is_directory=True)
    assert quotes._load_efinance() is None
    assert "efinance" not in sys.modules
    (package / "data").unlink()
    try:
        assert quotes._load_efinance().source == "example"
        (package / "data").mkdir()
        (package / "data/search-cache.json").symlink_to(tmp_path / "external.json")
        assert quotes._load_efinance() is None
    finally:
        sys.modules.pop("efinance", None)
    assert not (tmp_path / "external.json").exists()


@pytest.mark.parametrize("method", ["get_kline", "get_realtime_quote"])
def test_legacy_quote_providers_loaded_only_as_last_fallback(monkeypatch, method):
    from types import SimpleNamespace

    import pandas as pd

    from akshare_mcp.data_source import quotes

    source = quotes.QuotesMixin()
    source.ts_pro = None
    fake = SimpleNamespace(get_kline=lambda *a, **kw: [], get_realtime_quote=lambda *a, **kw: None)
    monkeypatch.setattr(quotes, "_tqcenter", fake)
    monkeypatch.setattr(quotes, "_get_tdx_local", lambda: fake)
    monkeypatch.setattr(quotes, "ts", None)
    monkeypatch.setattr(quotes, "baostock_client", None)
    monkeypatch.setenv("TDX_LOCAL_ONLY", "0")
    monkeypatch.setenv("TDX_TQCENTER_REQUIRED", "0")
    monkeypatch.setenv("DATA_SOURCE_KEEP_LEGACY_FALLBACK", "0")
    calls = []
    stock = SimpleNamespace(
        get_latest_quote=lambda codes: pd.DataFrame([{"最新价": 5.0, "名称": "test", "成交量": 0}]),
        get_quote_history=lambda code: pd.DataFrame(
            [{"日期": "2026-05-18", "开盘": 5, "收盘": 5, "最高": 5, "最低": 5, "成交量": 0, "成交额": 0}]
        ),
    )
    monkeypatch.setattr(quotes, "_load_efinance", lambda: calls.append(method) or SimpleNamespace(stock=stock))
    assert not getattr(source, method)("600519")
    assert not calls
    monkeypatch.setenv("DATA_SOURCE_KEEP_LEGACY_FALLBACK", "1")
    try:
        result = getattr(source, method)("600519")
        record = result[0] if method == "get_kline" else result
        assert record["source"] == "efinance"
        assert record["volume"] == 0
        assert calls == [method]
    finally:
        quotes.shutdown_efinance_executor(wait=True)

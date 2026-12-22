"""Warmup services retain the probe, error and external-source contracts."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from akshare_mcp.services.market_data_sync import core_market, factor_context


class _RequestsForbiddenError(RuntimeError):
    """Raised by the test stub to assert no blocking requests.* call happened."""


def _patch_blocking_requests(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Replace requests.get / requests.post with stubs that raise.

    Returns a counter dict the caller can inspect to confirm no calls were
    made. Raising from the stub gives a hard stack trace if the script
    accidentally goes through a blocking path.
    """
    counter = {"calls": 0}
    try:
        import requests  # type: ignore[import-not-found]
    except ImportError:
        return counter

    def _forbidden(*_args: object, **_kwargs: object) -> object:
        counter["calls"] += 1
        raise _RequestsForbiddenError(
            "warmup mode must not call requests.get / requests.post"
        )

    monkeypatch.setattr(requests, "get", _forbidden, raising=False)
    monkeypatch.setattr(requests, "post", _forbidden, raising=False)
    monkeypatch.setattr(requests, "request", _forbidden, raising=False)
    if hasattr(requests, "Session"):
        monkeypatch.setattr(requests.Session, "request", _forbidden, raising=False)
        monkeypatch.setattr(requests.Session, "get", _forbidden, raising=False)
        monkeypatch.setattr(requests.Session, "post", _forbidden, raising=False)
    return counter


def test_audit_sync_factor_context_warmup_mode_does_not_call_requests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """In warmup mode the factor_context script must take the probe-only
    branch and never hit requests.get / requests.post."""
    # Point at a throwaway DB so we don't pollute the real one.
    db_path = tmp_path / "warmup_contract.sqlite3"
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(db_path))

    counter = _patch_blocking_requests(monkeypatch)

    module = factor_context

    args = argparse.Namespace(
        codes="600519",
        scope_sources="explicit",
        active_pool_limit=2,
        task_run_limit=2,
        news_days=7,
        notice_days=7,
        item_limit=2,
    )

    monkeypatch.setattr(module, "_refresh_stock_fund_flow", AsyncMock(return_value={"updated": 0}))
    from aiask_quant_core.storage import run_with_db_cleanup
    exit_code = run_with_db_cleanup(module.run(args))
    assert isinstance(exit_code, int), "run must return an int exit code"
    # warmup probe-only path must not hit requests.* even once.
    assert counter["calls"] == 0, (
        f"warmup mode hit requests.* {counter['calls']} time(s); "
        "the probe-only path must skip the network ingest"
    )


def test_audit_sync_core_market_warmup_disables_external_gap_fill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """In warmup mode the core_market script must force ENABLE_EXTERNAL_GAP_FILL
    off, regardless of what the surrounding shell set."""
    db_path = tmp_path / "warmup_contract.sqlite3"
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("ENABLE_EXTERNAL_GAP_FILL", "1")
    monkeypatch.setenv("TDX_ENABLE_EXTERNAL_GAP_FILL", "1")

    module = core_market

    # We don't need TdxSyncService to do real work; we just want to verify
    # that the env override path runs and external_gap_fill_enabled() returns
    # False inside _run_tdx_core_tasks. We call the helper directly with an
    # empty universe and a stubbed TdxSyncService.
    captured: dict[str, str] = {}

    class _FakeTdxSyncService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def run_all(self) -> dict[str, object]:
            captured["ENABLE_EXTERNAL_GAP_FILL"] = os.environ.get(
                "ENABLE_EXTERNAL_GAP_FILL", "<unset>"
            )
            captured["TDX_ENABLE_EXTERNAL_GAP_FILL"] = os.environ.get(
                "TDX_ENABLE_EXTERNAL_GAP_FILL", "<unset>"
            )
            return {"summary": {"ok": 0, "skipped": 0, "failed": 0, "total": 0},
                    "tasks": []}

    # Patch the TdxSyncService import at the runtime path the module uses.
    fake_module = types.ModuleType("akshare_mcp.services.tdx_sync_service")
    fake_module.TdxSyncService = _FakeTdxSyncService  # type: ignore[attr-defined]
    monkeypatch.setitem(
        sys.modules, "akshare_mcp.services.tdx_sync_service", fake_module
    )

    asyncio.run(module._run_tdx_core_tasks([], warmup_mode=True))

    assert captured.get("ENABLE_EXTERNAL_GAP_FILL") == "0", (
        f"warmup mode failed to override ENABLE_EXTERNAL_GAP_FILL: "
        f"got {captured.get('ENABLE_EXTERNAL_GAP_FILL')!r}"
    )
    assert captured.get("TDX_ENABLE_EXTERNAL_GAP_FILL") == "0", (
        f"warmup mode failed to override TDX_ENABLE_EXTERNAL_GAP_FILL: "
        f"got {captured.get('TDX_ENABLE_EXTERNAL_GAP_FILL')!r}"
    )

    # And the env override must be restored after the call returns.
    assert os.environ.get("ENABLE_EXTERNAL_GAP_FILL") == "1"
    assert os.environ.get("TDX_ENABLE_EXTERNAL_GAP_FILL") == "1"


def test_audit_sync_core_market_full_mode_does_not_override_gap_fill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """In full mode the script must respect whatever the env says."""
    db_path = tmp_path / "warmup_contract.sqlite3"
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("ENABLE_EXTERNAL_GAP_FILL", "1")

    module = core_market

    captured: dict[str, str] = {}

    class _FakeTdxSyncService:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def run_all(self) -> dict[str, object]:
            captured["ENABLE_EXTERNAL_GAP_FILL"] = os.environ.get(
                "ENABLE_EXTERNAL_GAP_FILL", "<unset>"
            )
            return {"summary": {"ok": 0, "skipped": 0, "failed": 0, "total": 0},
                    "tasks": []}

    fake_module = types.ModuleType("akshare_mcp.services.tdx_sync_service")
    fake_module.TdxSyncService = _FakeTdxSyncService  # type: ignore[attr-defined]
    monkeypatch.setitem(
        sys.modules, "akshare_mcp.services.tdx_sync_service", fake_module
    )

    asyncio.run(module._run_tdx_core_tasks([], warmup_mode=False))

    assert captured.get("ENABLE_EXTERNAL_GAP_FILL") == "1", (
        "full mode must not override the user-set ENABLE_EXTERNAL_GAP_FILL"
    )


# -----------------------------------------------------------------------------
# T3 helper: structured error message format (R1.5)
# -----------------------------------------------------------------------------

def test_format_error_emits_grep_friendly_prefix() -> None:
    """The structured error format must always start with the audit prefix
    and carry a reason= and task_type= field so operators can grep without
    being confused by free-form messages."""
    for module, task_type in [(core_market, "core_market"), (factor_context, "factor_context")]:
        msg = module._format_error(
            task_type=task_type,
            reason="something_went_wrong",
            db_path="/tmp/x.sqlite3",
            mode="warmup",
        )
        assert msg.startswith(f"[audit_sync_{task_type}]"), msg
        assert "reason=something_went_wrong" in msg, msg
        assert f"task_type={task_type}" in msg, msg
        assert "db_path=/tmp/x.sqlite3" in msg, msg
        assert "mode=warmup" in msg, msg

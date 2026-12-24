"""Exercise the strategy manager's optional service paths after package moves."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.asyncio
async def test_personal_repair_runs_real_orchestration_and_rechecks_once(monkeypatch):
    from akshare_mcp.services import strategy_recompile_backfill
    from akshare_mcp.services.strategy_acceptance_remediation import StrategyAcceptanceRemediationService
    from akshare_mcp.tools.managers import strategy_mgr_lifecycle
    from akshare_mcp.tools.managers.strategy_mgr_crud import _personal_support

    strategy = {"id": "personal", "strategy_type": "momentum", "status": "draft"}
    db = SimpleNamespace(get_strategy=AsyncMock(return_value=strategy))
    recompile = Mock(return_value={"status": "skipped", "reason": "not_applicable"})
    monkeypatch.setattr(strategy_recompile_backfill, "build_trend_strategy_recompile_backfill", recompile)
    market = AsyncMock(return_value={})
    monkeypatch.setattr(StrategyAcceptanceRemediationService, "_load_market_data", market)
    calls = {}
    for name in ("review_report_recheck", "submission_replay", "execution_audit_acceptance"):
        calls[name] = AsyncMock(return_value={"success": True, "data": {}})
        monkeypatch.setattr(strategy_mgr_lifecycle, f"handle_{name}", calls[name])

    report, refreshed, warnings = await _personal_support._run_personal_strategy_post_update_pipeline(db, strategy)
    assert not warnings
    assert refreshed == strategy
    assert report["overall_status"] == "completed"
    assert report["recompile"]["reason"] == "not_applicable"
    assert report["backtest"]["reason"] == "market_data_missing"
    recompile.assert_called_once()
    market.assert_awaited_once_with(db, strategy, history_limit=1200)
    for name, callback in calls.items():
        callback.assert_awaited_once()
        assert callback.await_args.args[1]["strategy_id"] == "personal"
        assert report[name]["status"] == "completed"


@pytest.mark.asyncio
async def test_rank_applies_rrf_to_the_selected_metric(monkeypatch):
    from akshare_mcp.tools.managers.strategy_mgr_crud import handlers_personal

    async def enrich(db, row, semaphore):
        return dict(row)

    monkeypatch.setattr(handlers_personal, "_enrich_rank_strategy", enrich)
    db = SimpleNamespace(
        list_strategies=AsyncMock(
            return_value=[
                {"id": "first", "max_drawdown": 0.25},
                {"id": "second", "max_drawdown": 0.04},
            ]
        )
    )
    reply = await handlers_personal.handle_rank(db, {"limit": 1, "sort_by": "max_drawdown"})
    assert reply["success"]
    assert reply["data"]["count"] == 2
    (row,) = reply["data"]["strategies"]
    assert row["id"] == "second" and row["rrf_score"] == round(1 / 61, 6)


@pytest.mark.asyncio
async def test_strategy_detail_reads_connected_vector_services(monkeypatch):
    from akshare_mcp.services import vector_platform
    from akshare_mcp.tools.managers.strategy_mgr_crud import _support

    db = object()
    platform = SimpleNamespace(
        find_similar_profiles=AsyncMock(return_value=[{"id": "similar"}]),
        list_profiles=AsyncMock(return_value=[{"id": "own"}]),
        list_index_snapshots=AsyncMock(return_value=[{"id": "latest"}]),
    )
    monkeypatch.setattr(vector_platform, "get_strategy_vector_platform", lambda: platform)
    assert await _support._load_similar_vector_profiles(db, "s") == [{"id": "similar"}]
    assert await _support._load_vector_profiles(db, "s", limit=23) == [{"id": "own"}]
    assert await _support._load_latest_vector_index_snapshot(db) == {"id": "latest"}
    platform.find_similar_profiles.assert_awaited_once_with(db, "s", limit=5)
    platform.list_profiles.assert_awaited_once_with(db, strategy_id="s", limit=20)
    platform.list_index_snapshots.assert_awaited_once_with(db, index_name="strategy_behavior", limit=1)


def test_signal_quality_does_not_swallow_missing_local_imports(monkeypatch):
    from akshare_mcp.services import signal_quality_registry
    from akshare_mcp.tools.managers.strategy_mgr_crud import _support

    registry = SimpleNamespace(
        drift_check=lambda: {"ok": True},
        recent_probability=lambda n: [n],
        recent_sentiment=lambda n: [0],
        recent_factor=lambda n: [],
    )
    monkeypatch.setattr(signal_quality_registry, "get_default_signal_quality_registry", lambda: registry)
    monkeypatch.setattr(
        signal_quality_registry, "get_default_signal_quality_registry_snapshot", lambda: {"rows": 2}
    )
    response = _support._load_signal_quality_registry_snapshot()
    assert response["snapshot"] == {"rows": 2} and response["drift"] == {"ok": True}
    assert response["recent_probability"] == [5]
    assert response["recent_sentiment"] == [0]

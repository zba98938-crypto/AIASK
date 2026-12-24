from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [True, False])
async def test_collector_prioritizes_effective_factors_and_keeps_seed_factors(monkeypatch, read_only):
    from strategy_factory.application import collect
    from strategy_factory.application.research import factor_effectiveness

    select = AsyncMock(return_value=["value", "momentum", "value"])
    monkeypatch.setattr(factor_effectiveness, "select_effective_factors", select)
    monkeypatch.setattr(collect, "FACTORY_RESEARCH_FACTORS", ["momentum", "growth"])
    monkeypatch.setattr(collect, "get_strategy_factory_package", SimpleNamespace)
    monkeypatch.setattr(collect, "resolve_event_runtime_mode", lambda: "off")
    monkeypatch.setattr(
        collect,
        "resolve_session_date",
        AsyncMock(
            return_value={
                "source": collect.SESSION_SOURCE_SYNCED,
                "date": date(2026, 10, 30),
            }
        ),
    )
    db = SimpleNamespace(
        get_klines=AsyncMock(return_value=[{"close": 90}]),
        get_limit_up_stats=AsyncMock(return_value={}),
        get_factor_ic_history=AsyncMock(return_value=[{"ic_value": 0.0}]),
        count_strategies_by_type=AsyncMock(return_value={}),
        save_daily_snapshot=AsyncMock(),
        list_strategies=AsyncMock(return_value=[]),
    )
    collector = collect.DataCollector(
        sentiment_analyzer_factory=lambda: SimpleNamespace(
            calculate_fear_greed_index=lambda *_: {"index": 44, "level": "neutral"},
        )
    )
    snapshot = await collector.collect(db, read_only=read_only)
    select.assert_awaited_once_with(db)
    assert [call.args[0] for call in db.get_factor_ic_history.await_args_list] == ["value", "momentum", "growth"]
    assert snapshot["factor_ic"] == {"value": 0.0, "momentum": 0.0, "growth": 0.0}
    assert db.save_daily_snapshot.await_count == int(not read_only)

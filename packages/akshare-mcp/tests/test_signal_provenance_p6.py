from akshare_mcp.services.signal_tracker import (
    _classify_signal_source_kind,
    _normalize_signal_events,
)


def test_source_kind_preserves_explicit_native_reconstructed_proxy_manual_and_unknown():
    for expected in ("native", "reconstructed", "proxy", "manual", "unknown"):
        assert (
            _classify_signal_source_kind(
                {"signal_source": expected},
                execution_semantic_mode="compiled_dsl",
                action_source="dsl_entry",
            )
            == expected
        )


def test_source_kind_infers_proxy_and_reconstruction_without_overwriting_action_source():
    bars = [{"date": "2026-07-01", "close": 10}]
    events = _normalize_signal_events(
        bars,
        [
            {
                "index": 0,
                "signal": 1,
                "action": "enter",
                "action_source": "free_data_ma_cross",
            },
            {
                "index": 0,
                "signal": -1,
                "action": "exit",
                "signal_source": "reconstructed",
            },
        ],
        execution_semantic_mode="compiled_dsl",
    )
    assert events[0]["signal_source_kind"] == "proxy"
    assert events[0]["action_source"] == "dsl_entry"
    assert events[1]["signal_source_kind"] == "reconstructed"
    assert events[1]["action_source"] == "dsl_exit"


def test_explicit_proxy_or_reconstruction_cannot_be_promoted_by_normalization():
    for extra in [
        {"signal_source_kind": "proxy"},
        {"signal_source": "native", "action_source": "free_data_ma_cross"},
    ]:
        assert (
            _classify_signal_source_kind(
                extra, execution_semantic_mode="compiled_dsl", action_source="dsl_entry"
            )
            == "proxy"
        )
    assert (
        _classify_signal_source_kind(
            {}, execution_semantic_mode="paper", action_source="paper"
        )
        == "unknown"
    )


def test_native_index_zero_has_provenance():
    from akshare_mcp.services.signal_tracker import _build_signal_tracking_artifacts

    class Entry:
        def generate_signal_events_from_klines(self, rows):
            return [{"index": 0, "signal": 1}]

    row = _build_signal_tracking_artifacts(
        Entry(),
        [{"date": "2026-06-01", "close": 10}],
        execution_semantic_mode="compiled_dsl",
    )
    assert row["signal_row"]["signal_source_kind"] == "native"


def test_native_no_event_does_not_seed_a_proxy_or_expand_symbols(monkeypatch):
    import asyncio
    from datetime import date
    from akshare_mcp.services.signal_tracker import SignalTracker

    class Data:
        def __init__(self):
            self.rows = []
            self.calls = []

        async def get_signals(self, *args, **kwargs):
            return self.rows

        async def get_klines(self, code, **kwargs):
            self.calls.append((code, kwargs.get("end_date")))
            return [
                {"date": f"2026-06-{i:02}", "close": float(i)} for i in range(1, 25)
            ]

        async def save_signals(self, sid, day, rows):
            self.rows.extend(rows)
            return len(rows)

    monkeypatch.setenv("FREE_EVIDENCE_FORCE_BUY", "1")
    tracker = SignalTracker()
    db = Data()
    strategy = {
        "id": "s",
        "strategy_type": "buy_and_hold",
        "params": {"target_symbols": ["600000"]},
    }
    today = date(2026, 6, 23)
    result = asyncio.run(tracker._generate_signals(db, strategy, as_of=today))
    assert not db.rows
    assert db.calls == [("600000", "2026-06-23")]
    assert result["reason"] == "native_no_signal" and result["signals_generated"] == 0
    strategy["params"] = {}
    assert (
        asyncio.run(tracker._generate_signals(db, strategy, as_of=today))["reason"]
        == "execution_universe_missing"
    )
    assert len(db.calls) == 1


def test_restart_preserves_proxy_provenance_and_prevents_paper_entry(initialized_db):
    import asyncio
    from datetime import date
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from akshare_mcp.services.incubation import StrategyIncubationService

    async def run():
        path = initialized_db
        driver = SQLiteAdapter(path=path)
        await driver.initialize()
        strategy = {
            "id": "proxy",
            "name": "Proxy",
            "strategy_type": "rsi",
            "params": {"target_symbols": ["600000"]},
            "status": "submitted",
        }
        day = date(2026, 6, 23)
        try:
            await driver.save_strategy(strategy)
            assert (
                await driver.save_signals(
                    "proxy",
                    day,
                    [{"code": "600000", "signal": 1, "signal_source_kind": "proxy"}],
                )
                == 1
            )
        finally:
            await driver.close()
        driver = SQLiteAdapter(path=path)
        await driver.initialize()
        try:
            row = (await driver.get_signals("proxy"))[0]
            assert row["signal_source_kind"] == "proxy"
            result = await StrategyIncubationService().sync_signals_to_orders(
                driver, strategy, day
            )
            assert result["created_count"] == 0
            assert result["skip_reason_counts"] == {"non_native_signal": 1}
        finally:
            await driver.close()

    asyncio.run(run())

"""Isolated P8 controls. The signal and fills must come from the saved strategy."""

from datetime import date, timedelta
from copy import deepcopy

import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from aiask_quant_core.backtest import StrategyRegistry
from akshare_mcp.services.factor_mining_factory.engines.base import FactorCandidate
from akshare_mcp.services.factor_mining_factory.pool.active_pool import ActiveFactorPool
from akshare_mcp.services.factor_mining_factory.pool.storage import (
    save_factor_to_pool,
    load_active_pool_from_db,
    ensure_factor_pool_tables,
)
from akshare_mcp.services.factor_candidate_compiler import compile_factor_candidate
from akshare_mcp.services.factor_evidence_identity import build_factor_evidence_identity
from strategy_factory.domain.spawner import StrategySpawner


async def factor_input(db, direction=1):
    factor = FactorCandidate(
        name="gp_test",
        family="momentum",
        generation_engine="gp_classic",
        expression_dsl="ts_mean(close, 2) / ts_mean(close, 5) - 1",
        inputs=["close"],
        hypothesis="bounded reversal control",
        generation_trace={"mining_run_id": "mining-test"},
    )
    identity = build_factor_evidence_identity(
        compile_factor_candidate(factor.to_validation_dict()),
        codes=[str(600000 + i) for i in range(100)],
        horizon_days=5,
        lookback_bars=200,
        max_dates=60,
        min_cross_section=80,
    )
    audit = {"available": True, "risk_level": "low"}
    factor.validation_result = {
        "success": True,
        "rating": {
            "grade": "A",
            "governance": {
                "admission_blocked": False,
                "quality_profile": "strict",
                "required_audits_complete": True,
            },
        },
        "lookahead_audit": audit,
        "multiple_testing": audit,
        "metrics": {
            "sample_dates": 60,
            "rank_ic_mean": 0.05 * direction,
            "rank_ic_ir": 0.4 * direction,
            "positive_ratio": 0.7 if direction == 1 else 0.2,
            "negative_ratio": 0.2 if direction == 1 else 0.7,
        },
        "coverage": {"avg_cross_section_n": 100},
        "persisted_outputs": {
            "enabled": True,
            "ic_history_rows": 60,
            "factor_key": identity["factor_key"],
            "evidence_identity": identity,
        },
    }
    result = await ActiveFactorPool().admit_batch([factor])
    assert result and result[0]["promoted_active"], factor.generation_trace
    record = result[0]["record"]
    record.update(
        last_evaluated_at="2026-06-01T00:00:00Z", admission_date="2026-06-01T00:00:00Z"
    )
    await ensure_factor_pool_tables(db)
    assert (await save_factor_to_pool(db, record))["saved"]
    return (await load_active_pool_from_db(db))[0]


def spawn_factor(record):
    return StrategySpawner()._from_factor_pool(
        {
            "factory_pool_factors": [record],
            "as_of": "2026-06-01T08:00:00Z",
            "target_symbols": ["600000"],
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", [1, -1])
async def test_pool_formula_survives_storage_and_executes_signed_once(
    initialized_db, direction
):
    db = SQLiteAdapter(path=initialized_db)
    await db.initialize()
    try:
        factor = await factor_input(db, direction)
        (item,) = spawn_factor(factor)
        assert item["strategy_type"] == "mined_factor_timing"
        assert (
            item["diagnostic_only"]
            and item["params"]["factor_execution"]["direction"] == direction
        )
        instance, mode = StrategyRegistry.create_runtime_strategy(
            item["strategy_type"], item["params"]
        )
        bars = [
            {
                "date": str(date(2026, 5, 1) + timedelta(days=i)),
                "close": 10.0 if i < 10 else 11.0,
            }
            for i in range(11)
        ]
        assert instance.factor_values(bars).iloc[-1] == pytest.approx(
            direction * (10.5 / 10.2 - 1)
        )
        tampered = deepcopy(factor)
        tampered["expression_dsl"] = "close"
        assert not spawn_factor(tampered)
        tampered = deepcopy(factor)
        tampered["last_evaluated_at"] = "2026-06-01T09:00:00Z"
        assert not spawn_factor(tampered)
        with pytest.raises(ValueError):
            StrategyRegistry.create_runtime_strategy(
                item["strategy_type"], dict(item["params"], dsl={"entry": {}})
            )
    finally:
        await db.close()


def test_rank_measurement_identity_shared_with_execution_and_zeros_are_not_negative_hits():
    from aiask_quant_core.factor_evidence import (
        build_factor_evidence_identity as core_identity,
    )
    from akshare_mcp.services.factor_mining_factory.quality import (
        evaluate_validation_evidence,
    )

    compiled = compile_factor_candidate(
        {
            "name": "rank_test",
            "hypothesis": "rank check",
            "expression_dsl": "rank(close)",
            "inputs": ["close"],
        }
    )
    args = dict(
        codes=["600000"],
        horizon_days=5,
        lookback_bars=200,
        max_dates=60,
        min_cross_section=80,
    )
    assert core_identity(compiled, **args) == build_factor_evidence_identity(
        compiled, **args
    )
    result = evaluate_validation_evidence(
        {
            "metrics": {
                "rank_ic_mean": -0.05,
                "rank_ic_ir": -0.4,
                "positive_ratio": 0.1,
                "negative_ratio": 0.25,
                "sample_dates": 60,
            }
        }
    )
    assert result["summary"]["positive_ratio"] == 0.25


def event_input():
    from akshare_mcp.services.strategy_spec.dsl_builder import (
        _build_single_name_trend_dsl,
    )

    anchor = dict(
        event_id="event-control",
        event_type="announcement",
        source="market_events_normalized",
        source_doc_uids=["doc-control"],
        source_tier="tier_a",
        occurrence_status="verified",
        evidence_time="2026-06-01T01:00:00Z",
        verified_event_anchor=True,
        themes=[{"theme_code": "control", "target_symbols": ["600000"]}],
    )
    (item,) = StrategySpawner()._from_event_driven(
        {"event_driven": {"events": [anchor]}}
    )
    assert item["research_task"]["source_doc_uids"] == ["doc-control"]
    params = item["params"]
    params["dsl"] = _build_single_name_trend_dsl(
        item["strategy_type"],
        params=params,
        trade_plan={},
        holding_horizon={},
        instrument_profile={},
        risk_rules={},
    )
    params.update(target_symbols=item["target_symbols"], diagnostic_only=True)
    item.update(diagnostic_observation=True, diagnostic_only=True)
    return item


def market():
    day = date(2026, 6, 1)
    rows = []
    for i in range(-60, 45):
        session = day + timedelta(days=i)
        if session.weekday() >= 5:
            continue
        price = (
            round(10 + i * 0.01, 2)
            if i < 0
            else [10.4, 10.5, 9.92, 9.95, 9.95][min(i, 4)]
        )
        opening = rows[-1]["close"] if rows else price
        rows.append(
            dict(
                date=str(session),
                code="600000",
                close=price,
                open=opening,
                high=max(price, opening) + 0.01,
                low=min(price, opening) - 0.01,
                volume=5000000 if i == 0 else 1000000,
                amount=price * 1000000,
            )
        )
    return rows


async def run_chain(path, kind, *, fault=False, pending_snapshot=None, run_id=None):
    from strategy_factory.application.submission.identity import CandidateIdentity
    from strategy_factory.application.submission.persistence import (
        StrategyUpsertService,
    )
    from strategy_factory.infrastructure.factory_repository import FactoryRepository
    from strategy_factory.application.tradeability_gate import (
        build_tradeability_certificate,
    )
    from akshare_mcp.services.incubation import StrategyIncubationService
    from akshare_mcp.services.signal_tracker import SignalTracker
    from akshare_mcp.services.incubation_factory.forward_verifier import ForwardVerifier

    db = SQLiteAdapter(path=path)
    await db.initialize()
    sid = "control-" + kind
    try:
        if kind == "factor":
            (candidate,) = spawn_factor(await factor_input(db))
        else:
            candidate = event_input()
        if run_id is not None:
            candidate["factory_run_id"] = run_id
            await db.save_strategy_factory_run({
                "run_id": run_id,
                "status": "success",
                "summary": {"mode": "fixture", "input_kind": kind},
            })
        rows = market()
        candidate["params"]["trade_start_index"] = sum(
            x["date"] < "2026-06-01" for x in rows
        )
        gate = build_tradeability_certificate(candidate)
        assert gate["status"] != "paper_validated"
        data = CandidateIdentity._build_strategy_data(sid, sid, candidate, {})
        assert await StrategyUpsertService().persist_candidate(
            strategy_id=sid,
            candidate=candidate,
            data=data,
            metrics={},
            validation_report=None,
            risk_report=None,
            gate=gate,
            repository=FactoryRepository(db),
            refresh_existing=False,
            read_only=False,
        )
        strategy = await db.get_strategy(sid)
        for key in (
            "trade_start_index",
            "factor_execution",
            "factor_dsl",
            "factor_pool_validation_summary",
            "research_only",
            "diagnostic_only",
            "dsl",
        ):
            if key in candidate["params"]:
                assert candidate["params"][key] == data["params"].get(key), key
                assert candidate["params"][key] == strategy["params"].get(key), key
        assert strategy["status"] in {"diagnostic", "submitted"}
        await db.save_klines("600000", rows)
        tracker = SignalTracker()
        service = StrategyIncubationService()
        daily = []
        for i in range(5):
            day = date(2026, 6, 1) + timedelta(days=i)
            if i == 1 and fault:
                async with db.acquire() as conn:
                    await conn.execute(
                        "CREATE TRIGGER stop_fill BEFORE INSERT ON paper_trades BEGIN SELECT RAISE(ABORT,'crash'); END"
                    )
                with pytest.raises(Exception, match="crash"):
                    await service.settle_orders(db, strategy, signal_date=day)
                await db.close()
                db = SQLiteAdapter(path=path)
                await db.initialize()
                async with db.acquire() as conn:
                    assert await conn.fetchval("SELECT COUNT(*) FROM paper_trades") == 0
                    assert (
                        await conn.fetchval(
                            "SELECT COUNT(*) FROM paper_orders WHERE status='pending'"
                        )
                        == 1
                    )
                    await conn.execute("DROP TRIGGER stop_fill")
            settled = await service.settle_orders(db, strategy, signal_date=day)
            generated = await tracker._generate_signals(db, strategy, as_of=day)
            assert generated["status"] == "completed", generated
            saved = await tracker._create_signal_event_snapshot(
                db, strategy, generated, as_of=day
            )
            assert saved["count"] == 1 and not saved["errors"], saved
            synced = await service.sync_signals_to_orders(db, strategy, day)
            replay = await service.sync_signals_to_orders(db, strategy, day)
            assert not replay["created_count"]
            if i == 0 and pending_snapshot is not None:
                # Freeze the actual pending order, including committed WAL pages.
                from strategy_factory.cli.upgrade_factory_schema import _copy, _read

                with _read(path) as source:
                    _copy(source, pending_snapshot)
            daily.append(
                (
                    str(day),
                    generated["signals_generated"],
                    synced["created_count"],
                    settled["filled_count"],
                    synced["skip_reason_counts"],
                )
            )
        signals = await db.get_signals(sid)
        assert [item["signal"] for item in signals] == [-1, 1], daily
        assert all(item["signal_source_kind"] == "native" for item in signals)
        forward = await tracker.backfill_forward_returns(
            db, forward_days_list=[1, 5, 10, 20]
        )
        assert forward["computed"] >= 4, forward
        assert not (
            await tracker.backfill_forward_returns(db, forward_days_list=[1, 5, 10, 20])
        )["computed"]
        review = await ForwardVerifier().verify(db, strategy)
        async with db.acquire() as conn:
            trades = [
                dict(row)
                for row in await conn.fetch(
                    "SELECT * FROM paper_trades ORDER BY trade_time"
                )
            ]
            assert [x["trade_type"] for x in trades] == ["buy", "sell"], daily
            assert (
                trades[0]["position_id"]
                and trades[0]["position_id"] == trades[1]["position_id"]
            )
            assert trades[0]["quantity"] == trades[1]["quantity"] > 0
            assert all(x["signal_id"] and x["source_order_id"] for x in trades)
            account = await conn.fetchrow(
                "SELECT * FROM paper_accounts WHERE strategy_id=$1", sid
            )
            expected = (
                account["initial_capital"]
                + trades[1]["amount"]
                - trades[0]["amount"]
                - sum(t["commission"] for t in trades)
            )
            assert account["current_capital"] == pytest.approx(expected, abs=0.0001)
            assert not await conn.fetchval(
                "SELECT SUM(quantity) FROM paper_positions WHERE account_id=$1",
                account["id"],
            )
        return dict(
            daily=daily,
            trades=trades,
            signals=signals,
            gate=gate["status"],
            forward=forward,
            review=review,
            account=dict(account),
            input=candidate,
            mode="fixture",
            business_accepted=0,
        )
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["factor", "event"])
@pytest.mark.parametrize("fault", [False, True])
async def test_isolated_native_roundtrip(initialized_db, kind, fault, monkeypatch):
    monkeypatch.setenv("STRATEGY_FACTORY_FORWARD_RETURN_PROVIDER_REFRESH_ENABLED", "0")
    await run_chain(initialized_db, kind, fault=fault)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["factor", "event"])
async def test_readonly_trace_binds_source_version_and_account_in_both_directions(
    initialized_db, kind, monkeypatch
):
    import sqlite3
    from contextlib import closing
    from strategy_factory.cli.trace_paper import trace

    monkeypatch.setenv("STRATEGY_FACTORY_FORWARD_RETURN_PROVIDER_REFRESH_ENABLED", "0")
    result = await run_chain(initialized_db, kind)
    source = (
        "document:doc-control"
        if kind == "event"
        else "factor:" + result["input"]["params"]["factor_execution"]["factor_key"]
    )
    trade = "trade:" + result["trades"][0]["id"]
    original = initialized_db.read_bytes()
    upstream = trace(initialized_db, "control-" + kind, trade)
    assert source in upstream["ancestors"]
    report = trace(initialized_db, "control-" + kind, source)
    assert trade in report["descendants"]
    assert report["status"] == "reconciled" and report["closed_round_trips"] == 1
    assert report["net_pnl"] == pytest.approx(-534.7056)
    assert len([x for x in report["descendants"] if x.startswith("forward:")]) == 8
    assert initialized_db.read_bytes() == original
    with closing(sqlite3.connect(initialized_db)) as conn, conn:
        conn.execute(
            "UPDATE paper_trades SET account_id='other' WHERE trade_type='buy'"
        )
    with pytest.raises(ValueError, match="trade_binding"):
        trace(initialized_db, "control-" + kind, trade)


@pytest.mark.asyncio
async def test_replay_timestamp_tracks_changes_only(initialized_db, monkeypatch):
    """An identical write after a clock tick must preserve the original receipt."""
    monkeypatch.setenv("STRATEGY_FACTORY_FORWARD_RETURN_PROVIDER_REFRESH_ENABLED", "0")
    await run_chain(initialized_db, "event")
    db = SQLiteAdapter(path=initialized_db)
    await db.initialize()
    try:
        sid = "control-event"
        binding = await db.get_strategy_incubation_account(sid)
        account_id = binding["account_id"]
        account = await db.get_paper_account(account_id)
        position = dict(
            account_id=account_id,
            stock_code="000001",
            quantity=1,
            cost_price=10,
            current_price=10,
            market_value=10,
            profit_rate=0,
        )
        await db.save_paper_position(position)
        old = "2000-01-01 00:00:00"
        async with db.acquire() as conn:
            for table in (
                "paper_positions",
                "paper_accounts",
                "strategy_incubation_accounts",
            ):
                await conn.execute(f"UPDATE {table} SET updated_at=$1", old)
        fields = {
            k: binding[k] for k in ("stage", "status", "source_run_id", "metadata")
        }
        before = [
            await db.save_paper_position(position),
            await db.save_paper_account(account),
            await db.save_strategy_incubation_account(sid, account_id, **fields),
        ]
        assert [str(row["updated_at"]) for row in before] == [old] * 3
        after = [
            await db.save_paper_position({**position, "current_price": 11}),
            await db.save_paper_account({**account, "archived_reason": "changed"}),
            await db.save_strategy_incubation_account(
                sid, account_id, **{**fields, "source_run_id": "changed"}
            ),
        ]
        assert all(row["updated_at"] and str(row["updated_at"]) != old for row in after)
        assert after[0]["current_price"] == 11
        assert after[1]["archived_reason"] == after[2]["source_run_id"] == "changed"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_paper_trace_requires_audited_fills_and_balanced_holdings(
    initialized_db, monkeypatch
):
    import sqlite3
    from contextlib import closing
    from strategy_factory.cli.trace_paper import trace

    monkeypatch.setenv("STRATEGY_FACTORY_FORWARD_RETURN_PROVIDER_REFRESH_ENABLED", "0")
    await run_chain(initialized_db, "event")
    pristine = initialized_db.read_bytes()
    cases = (
        (
            "DELETE FROM strategy_trade_position_fills WHERE fill_side='buy'",
            "audit_fill",
        ),
        (
            "UPDATE strategy_trade_position_fills SET quantity=quantity+1 WHERE fill_side='buy'",
            "audit_fill",
        ),
        (
            "UPDATE strategy_trade_position_fills SET signal_id='alien' WHERE fill_side='sell'",
            "audit_fill",
        ),
        (
            "UPDATE strategy_trade_position_fills SET trade_time='2099-01-01' WHERE fill_side='buy'",
            "audit_fill",
        ),
        (
            "UPDATE strategy_trade_position_fills SET commission=commission+1",
            "audit_fill",
        ),
        (
            "UPDATE strategy_trade_positions SET entry_shares=entry_shares+1",
            "position_reconciliation",
        ),
        ("UPDATE paper_positions SET quantity=100", "holding_reconciliation"),
        (
            "UPDATE paper_nav SET cash=cash+1 WHERE nav_date='2026-06-02'",
            "cash_reconciliation",
        ),
        (
            "UPDATE paper_nav SET total_value=total_value+1 WHERE nav_date='2026-06-03'",
            "nav_reconciliation",
        ),
        ("UPDATE paper_accounts SET total_value=total_value+1", "nav_reconciliation"),
        (
            "UPDATE paper_orders SET price=price+1 WHERE direction='sell'",
            "fill_reconciliation",
        ),
    )
    for sql, reason in cases:
        initialized_db.write_bytes(pristine)
        with closing(sqlite3.connect(initialized_db)) as db, db:
            assert db.execute(sql).rowcount
        with pytest.raises(ValueError, match=reason):
            trace(initialized_db, "control-event", "document:doc-control")
    initialized_db.write_bytes(pristine)
    report = trace(initialized_db, "control-event", "document:doc-control")
    fills = [node for node in report["descendants"] if node.startswith("fill:")]
    assert len(fills) == 2
    assert all(
        "document:doc-control"
        in trace(initialized_db, "control-event", node)["ancestors"]
        for node in fills
    )

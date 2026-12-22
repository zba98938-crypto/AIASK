"""Execution, audits and cash projections use the caller's transaction."""

import json
from datetime import datetime

import pytest
from akshare_mcp.services.execution import paper
from akshare_mcp.storage import SQLiteAdapter


@pytest.mark.asyncio
async def test_execution_fill_and_audit_roll_back_together(tmp_path):
    db = SQLiteAdapter(tmp_path / "execution.sqlite")
    try:
        await db.paper_ledger.save_paper_account(
            {"id": "account", "initial_capital": 10000, "current_capital": 10000, "total_value": 10000},
        )
        async with db.acquire() as conn:
            with pytest.raises(RuntimeError, match="abort"):
                async with conn.transaction():
                    trade_id, commission = await paper.fill_order(
                        conn, "account", "600000", "buy", 100, 10.0, order_id="trade",
                        strategy_id="strategy", source_order_id="source", signal_id="signal", position_id="position",
                    )
                    assert (trade_id, commission) == ("trade", pytest.approx(0.30))
                    await paper.record_order_event(conn, "source", "filled", "account", "600000", {"price": 10.0})
                    order_event = await conn.fetchrow("SELECT * FROM order_events WHERE order_id='source'")
                    assert order_event["event_type"] == "filled"
                    assert json.loads(order_event["payload"])["order_id"] == "source"
                    trade, = await db.paper_ledger.list_strategy_paper_trades("strategy")
                    assert trade["source_order_id"] == "source"
                    assert trade["signal_id"] == "signal"
                    assert trade["position_id"] == "position"
                    assert trade["trade_time"] == trade["created_at"]
                    assert datetime.fromisoformat(trade["trade_time"]).tzinfo is None
                    assert (await db.paper_ledger.get_paper_account("account"))["current_capital"] == pytest.approx(8999.70)
                    assert (await db.paper_ledger.get_paper_account("account"))["total_value"] == pytest.approx(9999.70)
                    assert (await db.paper_ledger.list_paper_positions("account"))[0]["quantity"] == 100
                    assert await paper.get_sellable_quantity(conn, "account", "600000") == 0
                    fill, = await conn.fetch("SELECT * FROM strategy_trade_position_fills")
                    assert fill["fill_id"] == "fill_trade"
                    assert fill["order_id"] == "source"
                    assert fill["quantity"] == 100
                    assert json.loads(fill["payload"]) == {"source": "paper_trading_fill"}
                    assert datetime.fromisoformat(fill["trade_time"]).tzinfo is not None
                    assert await conn.fetchval("SELECT remaining_shares FROM strategy_trade_positions") == 100
                    raise RuntimeError("abort")
            for table in ("paper_trades", "paper_positions", "strategy_trade_position_fills", "strategy_trade_positions", "order_events"):
                assert await conn.fetchval(f"SELECT COUNT(*) FROM {table}") == 0, table
            assert (await db.get_paper_account("account"))["current_capital"] == 10000
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_execution_buy_and_sell_preserve_cost_and_single_position(tmp_path):
    db = SQLiteAdapter(tmp_path / "roundtrip.sqlite")
    try:
        await db.save_paper_account({"id": "a", "initial_capital": 10000, "current_capital": 10000, "total_value": 10000})
        async with db.acquire() as conn, conn.transaction():
            await paper.fill_order(conn, "a", "600000", "buy", 100, 10, order_id="first", position_id="p")
            await paper.fill_order(conn, "a", "600000", "buy", 100, 12, order_id="second", position_id="p")
            with pytest.raises(ValueError, match=r"T\+1"):
                await paper.fill_order(conn, "a", "600000", "sell", 100, 13, order_id="early", position_id="p")
            await conn.execute("UPDATE paper_trades SET trade_time='2020-01-01 10:00:00'")
            assert await paper.get_sellable_quantity(conn, "a", "600000") == 200
            await paper.fill_order(conn, "a", "600000", "sell", 100, 13, order_id="third", position_id="p")
            position, = await db.list_paper_positions("a")
            assert position["quantity"] == 100
            assert position["cost_price"] == 11.0
            assert position["market_value"] == 1300.0
            await paper.fill_order(conn, "a", "600000", "sell", 100, 14, order_id="last", position_id="p")
        assert await db.list_paper_positions("a") == []
        assert await db.get_paper_order_summary("a") == {
            "total_orders": 0, "filled_orders": 0, "total_trades": 4, "trade_amount": 4900.0,
        }
        assert (await db.get_paper_account("a"))["total_value"] == pytest.approx(10498.53)
        assert await db.fetchval("SELECT status FROM strategy_trade_positions WHERE position_id='p'") == "closed"
        assert await db.fetchval("SELECT COUNT(*) FROM strategy_trade_position_fills WHERE position_id='p'") == 4
    finally:
        await db.close()

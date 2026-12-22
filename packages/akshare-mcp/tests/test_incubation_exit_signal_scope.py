"""Exit decisions apply to exactly one eligible position and market session."""

from datetime import date
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from aiask_quant_core.storage.sqlite import SQLiteAdapter
from akshare_mcp.config import _strategy_factory_toggles as toggles
from akshare_mcp.services import incubation
from akshare_mcp.services.incubation_factory.runner import IncubationFactoryRunner
from strategy_factory.api.runtime import register_factory_schema


@pytest_asyncio.fixture
async def host(monkeypatch):
    register_factory_schema()
    db = SQLiteAdapter(":memory:")
    await db.initialize()
    try:
        db.connection.executescript("""
            INSERT INTO strategy_trade_positions(position_id,strategy_id,account_id,code,status,opened_at)
            VALUES ('pa','s1','a1','000001','open','2026-12-18T09:30:00+08:00'),
                   ('pb','s1','a1','000002','open','2026-12-18T09:30:00+08:00');
            INSERT INTO strategy_signals(strategy_id,signal_date,code,signal)
            VALUES ('s1','2026-12-21','000001',-1),
                   ('s1','2026-12-22','000001', 1),
                   ('s1','2026-12-17','000002',-1),
                   ('s2','2026-12-21','000002',-1);
        """)
        monkeypatch.setattr(toggles, "paper_execution_backlog_enabled", lambda: True)
        service = incubation.StrategyIncubationService()
        monkeypatch.setattr(incubation, "get_strategy_incubation_service", lambda: service)
        service.ensure_account = AsyncMock(return_value={"account": {"id": "a1"}})
        service._list_positions = AsyncMock(
            return_value=[
                {"stock_code": "000001", "quantity": 100},
                {"stock_code": "000002", "quantity": 300},
            ]
        )
        service._price_on_or_before = AsyncMock(return_value=12.5)
        service._record_domain_event = AsyncMock()
        yield db, service
    finally:
        await db.close()


def order(db, *, code="000001", account="a1", day="2026-12-21", status="pending", position="pa"):
    db.connection.execute(
        """
        INSERT INTO paper_orders(account_id,strategy_id,position_id,code,signal_date,status,direction,shares)
        VALUES (?,'s1',?,?,?,?,'sell',100)
    """,
        (account, position, code, day, status),
    )
    db.connection.commit()


async def cycle(db, day=21):
    return await IncubationFactoryRunner()._run_exit_signal_paper_execution(
        db, strategies=[{"id": "s1"}, {"id": "s1"}], as_of=date(2026, 12, day)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("day", [17, 19, 22, 23])
async def test_exclude_pre_open_future_and_superseded_sells(host, day):
    db, service = host
    result = await cycle(db, day)
    assert result["reason"] == "no_exit_signal_backlog", result
    service.ensure_account.assert_not_awaited()
    assert db.connection.execute("SELECT count(*) FROM paper_orders").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "previous",
    [
        {},
        {"code": "000002", "position": "pb", "status": "cancelled", "day": "2026-12-18"},
        {"code": "000002", "position": "pb", "status": "pending"},
        {"account": "a2", "position": "other"},
        {"day": "2026-12-23"},
        {"status": "cancelled"},
        {"status": "rejected"},
        {"status": "filled", "position": "prior", "day": "2026-12-15"},
    ],
)
async def test_create_one_order_for_a_and_preserve_b_on_retry(host, previous):
    db, service = host
    if previous:
        order(db, **previous)
    result = await cycle(db)
    assert result["status"] == "ok", result
    assert result["exit_orders_created"] == 1
    assert result["items"][0]["codes"] == ["000001"]
    assert result["items"][0]["exit_signal_count"] == 1
    assert result["items"][0]["open_position_count"] == 1
    assert (await cycle(db))["reason"] == "no_exit_signal_backlog"
    rows = db.connection.execute("""SELECT account_id,position_id,code,direction,shares,signal_date,status
        FROM paper_orders WHERE source='incubation_factory_exit_signal'""")
    assert [tuple(row) for row in rows] == [("a1", "pa", "000001", "sell", 100, "2026-12-21", "pending")]
    assert (
        db.connection.execute("SELECT status FROM strategy_trade_positions WHERE position_id='pb'").fetchone()[0]
        == "open"
    )
    service._price_on_or_before.assert_awaited_once_with(db, "000001", date(2026, 12, 21))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "submitted", "filled", "partially_filled"])
async def test_existing_position_sell_not_reissued(host, status):
    db, service = host
    order(db, status=status)
    result = await cycle(db)
    assert result["reason"] == "no_exit_signal_backlog", result
    service.ensure_account.assert_not_awaited()
    assert db.connection.execute("SELECT count(*) FROM paper_orders").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("opened_at", [None, "2026-12-22", "invalid"])
async def test_exit_requires_known_position_opened_by_the_signal_session(host, opened_at):
    db, service = host
    db.connection.execute("UPDATE strategy_trade_positions SET opened_at=? WHERE position_id='pa'", (opened_at,))
    assert (await cycle(db))["reason"] == "no_exit_signal_backlog"
    service.ensure_account.assert_not_awaited()


@pytest.mark.asyncio
async def test_position_reopened_under_same_symbol_after_selection_cannot_inherit_exit(host):
    db, service = host

    async def replace_position(*args):
        db.connection.execute("UPDATE strategy_trade_positions SET position_id='replacement' WHERE position_id='pa'")
        return {"account": {"id": "a1"}}

    service.ensure_account.side_effect = replace_position
    result = await cycle(db)
    assert result["exit_orders_created"] == 0
    assert db.connection.execute("SELECT count(*) FROM paper_orders").fetchone()[0] == 0
    service._price_on_or_before.assert_not_awaited()

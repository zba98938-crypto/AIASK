"""Execution services work without registering a tool or borrowing its module."""
import asyncio
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_risk_gate_uses_same_ledger_handle_and_rejects_over_limit():
    from akshare_mcp.services.execution.paper import check_risk_before_buy

    calls = []

    async def read_account(sql, account_id):
        calls.append((sql, account_id))
        return {"total_value": 1000, "initial_capital": 1000, "risk_rules": {}}

    conn = SimpleNamespace(fetchrow=read_account)
    assert await check_risk_before_buy(conn, "a1", "600000", 300) is None
    assert "单股仓位超限" in await check_risk_before_buy(conn, "a1", "600000", 300.01)
    assert len(calls) == 2 and all(key == "a1" for _, key in calls)


@pytest.mark.asyncio
async def test_runtime_resource_close_is_reusable():
    from akshare_mcp.services.execution import quotes
    pool = quotes.get_realtime_quote_executor()
    try:
        assert await asyncio.wrap_future(pool.submit(lambda: 7)) == 7
        quotes.shutdown_realtime_quote_executor(wait=True)
        with pytest.raises(RuntimeError):
            pool.submit(lambda: 0)
        assert quotes.get_realtime_quote_executor() is not pool
    finally:
        quotes.shutdown_realtime_quote_executor(wait=True)

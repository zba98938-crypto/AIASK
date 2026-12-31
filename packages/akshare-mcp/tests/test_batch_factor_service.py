"""The batch use case runs independently of MCP handlers and envelopes."""
import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta

import pytest


class FactorDb:
    def __init__(self):
        self.saved = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetch(self, *args):
        return [{"latest": "2026-10-16"}]

    async def get_klines(self, code, limit=252):
        end = date(2026, 10, 16)
        return [{"date": str(end - timedelta(days=79 - i)), "close": 10 + i / 10}
                for i in range(80)]

    async def get_financials(self, code, limit=8):
        return []

    async def get_stock_info(self, code):
        return {}

    async def save_factor_values_batch(self, rows):
        self.saved.extend(rows)


def test_service_persists_actual_factors_without_transport_envelope():
    from akshare_mcp.services.factors.batch import BatchFactorRequest, compute_batch_factors

    db = FactorDb()
    request = BatchFactorRequest(codes=("600519",), factors=("momentum", "quality"), compute_ic=False)
    result = asyncio.run(compute_batch_factors(request, db=db))
    assert result.data["computed_count"] == 1
    assert result.data["unmeasurable_counts"] == {"no_financial_snapshot": 1}
    assert result.data["error_count"] == 0
    assert db.saved[0]["factor_date"] == date(2026, 10, 16)
    assert db.saved[0]["values"]["momentum"] > 0
    assert "quality" not in db.saved[0]["values"]
    assert "success" not in result.data


def test_tool_adapter_preserves_service_result_and_source_chain():
    from akshare_mcp.services.factors.batch import BatchFactorRequest, compute_batch_factors
    from akshare_mcp.tools.managers.quant_mgr_classic import handle_batch_compute_factors

    params = {"codes": ["600519"], "factors": ["momentum"], "compute_ic": False}
    direct = asyncio.run(compute_batch_factors(BatchFactorRequest.from_mapping(params), db=FactorDb()))
    wrapped = asyncio.run(handle_batch_compute_factors(
        kw=params, get_db_fn=FactorDb,
        ok=lambda data, **meta: {"success": True, "data": data, **meta},
        fail=lambda message: {"success": False, "error": message},
    ))
    assert wrapped == {"success": True, "data": direct.data, "source_chain": direct.source_chain}


def test_scheduler_computes_and_persists_through_service():
    from akshare_mcp.services.factor_scheduler import FactorScheduler

    scheduler = FactorScheduler.__new__(FactorScheduler)
    scheduler.factors = ["momentum", "quality"]
    scheduler.batch_size = 1
    db = FactorDb()
    result = asyncio.run(scheduler._compute_factor_batch(db, ["600519", "000001"]))
    assert result["computed_count"] == 2
    assert result["error_count"] == 0
    assert {row["stock_code"] for row in db.saved} == {"600519", "000001"}
    assert result["unmeasurable_counts"] == {"no_financial_snapshot": 2}


@pytest.mark.parametrize("params", [{"codes": []}, {"codes": ["600519"], "factors": ["unknown"]}])
def test_invalid_requests_never_write(params):
    from akshare_mcp.services.factors.batch import BatchFactorRequest, compute_batch_factors

    db = FactorDb()
    with pytest.raises(ValueError):
        asyncio.run(compute_batch_factors(BatchFactorRequest.from_mapping(params), db=db))
    assert db.saved == []

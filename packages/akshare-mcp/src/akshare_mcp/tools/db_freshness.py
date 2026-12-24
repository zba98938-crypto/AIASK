"""MCP registration for db_freshness."""
from __future__ import annotations

from ..storage import get_db
from ..utils import fail
from ..utils import ok
from ..utils import validate_int_range
from ..utils import validate_stock_code_format
from akshare_mcp.services.market.freshness import (
    _calc_date_staleness,
    _get_all_tracked_codes,
    assess_market_temperature_cache_readiness,
    assess_p0_1_data_readiness,
    check_freshness,
    sync_stale,
)


def register(mcp):
    """注册数据库新鲜度检测工具。"""

    @mcp.tool()
    async def check_db_freshness(
        codes: list[str] | None = None,
        max_stale_days: int = 5,
    ):
        """检查数据库中 K 线数据的新鲜度

        扫描数据库中的股票 K 线数据，报告哪些过期、哪些缺失。

        Args:
            codes: 要检查的股票代码列表。为空时检查数据库中所有股票。
            max_stale_days: 最大允许过期天数（默认5天，即超过5天视为过期）
        """
        max_stale_days, stale_error = validate_int_range(max_stale_days, field_name="max_stale_days", minimum=0)
        if stale_error:
            return fail(stale_error)
        invalid_codes = [code for code in list(codes or []) if validate_stock_code_format(code)[1] is not None]
        if invalid_codes:
            return fail(f"存在无效股票代码: {', '.join(invalid_codes)}")
        if not codes:
            db = get_db()
            codes = await _get_all_tracked_codes(db)
            if not codes:
                return ok({
                    "message": "数据库中暂无 K 线数据",
                    "total": 0,
                })

        result = await check_freshness(codes, max_stale_days=max_stale_days)
        return ok(result)

    @mcp.tool()
    async def check_p0_1_data_readiness(
        codes: list[str] | None = None,
        max_stale_days: int = 5,
        factor_ic_max_stale_days: int = 5,
        max_codes: int = 200,
    ):
        """Read-only P0-1 data readiness check for K-lines and factor IC history."""
        max_stale_days, stale_error = validate_int_range(max_stale_days, field_name="max_stale_days", minimum=0)
        if stale_error:
            return fail(stale_error)
        factor_ic_max_stale_days, factor_error = validate_int_range(
            factor_ic_max_stale_days,
            field_name="factor_ic_max_stale_days",
            minimum=0,
        )
        if factor_error:
            return fail(factor_error)
        max_codes, max_codes_error = validate_int_range(max_codes, field_name="max_codes", minimum=0, maximum=10000)
        if max_codes_error:
            return fail(max_codes_error)

        normalized_codes = None
        if codes is not None:
            raw_codes = [codes] if isinstance(codes, str) else list(codes or [])
            normalized_codes = []
            invalid_codes = []
            for raw_code in raw_codes:
                normalized, code_error = validate_stock_code_format(raw_code)
                if code_error:
                    invalid_codes.append(str(raw_code))
                else:
                    normalized_codes.append(str(normalized))
            if invalid_codes:
                return fail(f"Invalid stock code(s): {', '.join(invalid_codes)}")

        result = await assess_p0_1_data_readiness(
            normalized_codes,
            max_stale_days=max_stale_days,
            factor_ic_max_stale_days=factor_ic_max_stale_days,
            max_codes=max_codes,
        )
        return ok(result)

    @mcp.tool()
    async def check_market_temperature_cache_readiness(
        as_of: str | None = None,
        max_stale_days: int = 1,
    ):
        """Read-only freshness check for the durable market-temperature cache."""
        max_stale_days, stale_error = validate_int_range(max_stale_days, field_name="max_stale_days", minimum=0)
        if stale_error:
            return fail(stale_error)
        normalized_as_of = str(as_of or "").strip() or None
        if normalized_as_of and _calc_date_staleness(normalized_as_of) is None:
            return fail(f"Invalid as_of date: {normalized_as_of}")

        result = await assess_market_temperature_cache_readiness(
            as_of=normalized_as_of,
            max_stale_days=max_stale_days,
        )
        return ok(result)

    @mcp.tool()
    async def sync_stale_klines(
        codes: list[str] | None = None,
        max_stale_days: int = 5,
    ):
        """同步过期的 K 线数据到数据库

        检查指定股票的 K 线新鲜度，对过期数据自动从 API 获取最新数据并写入数据库。

        Args:
            codes: 要同步的股票代码列表。为空时自动扫描数据库中所有过期股票。
            max_stale_days: 最大允许过期天数（默认5天）
        """
        max_stale_days, stale_error = validate_int_range(max_stale_days, field_name="max_stale_days", minimum=0)
        if stale_error:
            return fail(stale_error)
        invalid_codes = [code for code in list(codes or []) if validate_stock_code_format(code)[1] is not None]
        if invalid_codes:
            return fail(f"存在无效股票代码: {', '.join(invalid_codes)}")
        result = await sync_stale(
            codes, max_stale_days=max_stale_days,
        )
        return ok(result)

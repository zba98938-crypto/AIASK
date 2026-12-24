"""MCP registration for stop_levels."""
from __future__ import annotations

from ..utils import fail
from ..utils import resolve_existing_security_code_async
from akshare_mcp.services.analysis.stop_levels import (
    compute_stop_levels,
)


def register(mcp):
    """注册止损止盈计算工具。"""

    @mcp.tool()
    async def calculate_stop_levels(
        code: str,
        entry_price: float,
        direction: str = "long",
        atr_multiplier: float = 2.0,
        capital: float = 0,
        risk_per_trade: float = 0.02,
    ):
        """计算 ATR 止损/止盈/仓位

        给定入场价，计算:
        - ATR 动态止损 + 结构止损 (关键价位)
        - 1:1 / 1:2 / 1:3 风险收益比止盈位
        - 基于风险预算的建议仓位 (A 股整手)
        - 追踪止盈触发位

        Args:
            code: 股票代码
            entry_price: 入场价格
            direction: long (做多) 或 short (做空)
            atr_multiplier: ATR 倍数 (默认 2.0)
            capital: 总资金 (元)，填 0 则不计算仓位
            risk_per_trade: 单笔风险占比 (默认 0.02 即 2%)
        """
        direction = str(direction or "long").strip().lower()
        if direction not in {"long", "short"}:
            return fail("direction 必须为 long 或 short")
        normalized_code, _, error = await resolve_existing_security_code_async(code=code)
        if error:
            return fail(error)
        return await compute_stop_levels(
            normalized_code,
            entry_price,
            direction=direction,
            atr_multiplier=atr_multiplier,
            capital=capital,
            risk_per_trade=risk_per_trade,
        )

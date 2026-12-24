"""MCP registration for trade_plan."""
from __future__ import annotations

from ..utils import fail
from ..utils import resolve_existing_security_code_async
from akshare_mcp.services.analysis.trade_plan import (
    generate_plan,
)


def register(mcp):
    """注册交易计划生成工具。"""

    @mcp.tool()
    async def generate_trade_plan(
        code: str,
        capital: float = 1_000_000,
        risk_per_trade: float = 0.02,
        style: str = "balanced",
    ):
        """生成完整交易计划（信号融合 + 场景化方案）

        一次调用完成多源信号融合，输出:
        - 方向判断 + 置信度
        - 3 个信号 (主信号/触发信号/确认信号) 的简洁结论
        - 场景化入场方案 (每个带条件/入场价/止损/止盈/若错则...)
        - 关键价位 (带突破/跌破操作建议)
        - 仓位管理参数

        Args:
            code: 股票代码
            capital: 可用资金 (元，默认 100 万)
            risk_per_trade: 单笔风险占比 (默认 0.02 即 2%)
            style: aggressive (激进) / balanced (均衡) / conservative (保守)
        """
        normalized_code, _, error = await resolve_existing_security_code_async(code=code)
        if error:
            return fail(error)
        return await generate_plan(
            normalized_code, capital=capital, risk_per_trade=risk_per_trade, style=style,
        )

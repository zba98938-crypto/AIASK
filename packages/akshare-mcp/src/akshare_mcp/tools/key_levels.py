"""MCP registration for key_levels."""
from __future__ import annotations

from ..utils import fail
from ..utils import resolve_existing_security_code_async
from akshare_mcp.services.analysis.key_levels import (
    compute_key_levels,
)


def register(mcp):
    """注册关键价位工具。"""

    @mcp.tool()
    async def get_key_levels(
        code: str,
        lookback_days: int = 120,
    ):
        """计算股票的支撑/阻力关键价位（多方法投票）

        返回分级支撑/阻力位，每个价位附带:
        - strength: 1-5 强度 (多算法汇聚越多越强)
        - sources: 来源算法列表
        - confirmation: 确认条件
        - breach_action: 突破/跌破后的操作建议

        算法: Pivot Point + 成交密集区 + 斐波那契回撤 + 前高前低聚类 + 均线关键位

        Args:
            code: 股票代码
            lookback_days: 回看天数 (默认120)
        """
        normalized_code, _, error = await resolve_existing_security_code_async(code=code)
        if error:
            return fail(error)
        return await compute_key_levels(normalized_code, lookback_days=lookback_days)

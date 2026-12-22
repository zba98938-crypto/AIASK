"""MCP registration for finance."""
from __future__ import annotations

from akshare_mcp.services.market.finance import (
    get_financials,
    get_stock_info,
)


def register(mcp):
    mcp.tool()(get_financials)
    mcp.tool()(get_stock_info)

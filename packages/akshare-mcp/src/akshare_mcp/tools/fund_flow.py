"""MCP registration for fund_flow."""
from __future__ import annotations

from akshare_mcp.services.market.fund_flow import (
    get_block_trades,
    get_concept_fund_flow,
    get_dragon_tiger,
    get_margin_data,
    get_margin_ranking,
    get_north_fund,
    get_north_fund_holding,
    get_north_fund_top,
    get_sector_fund_flow,
    get_stock_fund_flow,
)


def register(mcp):
    mcp.tool()(get_north_fund)
    mcp.tool()(get_sector_fund_flow)
    mcp.tool()(get_concept_fund_flow)
    mcp.tool()(get_dragon_tiger)
    mcp.tool()(get_margin_data)
    mcp.tool()(get_margin_ranking)
    mcp.tool()(get_block_trades)
    mcp.tool()(get_north_fund_holding)
    mcp.tool()(get_north_fund_top)
    mcp.tool()(get_stock_fund_flow)

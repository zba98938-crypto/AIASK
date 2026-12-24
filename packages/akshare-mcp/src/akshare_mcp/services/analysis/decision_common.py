"""决策工具"""

from akshare_mcp.storage import get_db
from akshare_mcp.services import technical_analysis
from akshare_mcp.services import (
    add_evidence,
    create_chain,
    make_evidence,
    save_chain,
    set_conclusion,
    summarize_chain,
)
from akshare_mcp.services.decision_contracts import (
    get_unified_decision_details_payload,
    get_unified_decision_summary_payload,
)
from akshare_mcp.services.decision_context_builder import (
    build_stock_context as _build_stock_context,
    build_user_context as _build_user_context,
)
from akshare_mcp.services.decision_quant_builder import build_quant_context as _build_quant_context
from akshare_mcp.services.decision_event_builder import build_event_context as _build_event_context
from akshare_mcp.services.decision_rule_gate import build_rule_gates as _build_rule_gates
from akshare_mcp.services.decision_fusion import fuse_unified_decision as _fuse_unified_decision
from akshare_mcp.services.factor_calculator import factor_calculator
from akshare_mcp.utils import ok, fail, resolve_existing_security_code_async, resolve_security_code
import asyncio
import statistics
import time

from akshare_mcp.services.analysis.decision_helpers import (
    _maybe_float,
    _clamp,
    _estimate_volatility,
    _calibrate_buy_probability,
    _estimate_target_price,
    _build_threshold_backtest,
    _build_probability_quality,
    _build_prediction_interval,
    _context_section,
    _derive_contextual_decision,
    _filter_klines_by_as_of,
)
from akshare_mcp.services.analysis.investment_analysis import get_investment_analysis as _raw_get_investment_analysis


async def _resolve_existing_stock_code_or_fail(
    code: str | None = None,
    *,
    stock_code: str | None = None,
    symbol: str | None = None,
    ticker: str | None = None,
) -> tuple[str | None, dict | None]:
    normalized_code, _, error = await resolve_existing_security_code_async(
        code=code,
        stock_code=stock_code,
        symbol=symbol,
        ticker=ticker,
    )
    if error:
        return None, fail(error)
    return normalized_code, None


async def get_investment_analysis(
    code: str | None = None,
    stock_code: str | None = None,
    symbol: str | None = None,
    ticker: str | None = None,
) -> dict:
    """按调用方的存储配置读取投资分析所需数据。"""
    code, error_response = await _resolve_existing_stock_code_or_fail(
        code=code,
        stock_code=stock_code,
        symbol=symbol,
        ticker=ticker,
    )
    if error_response is not None:
        return error_response
    return await _raw_get_investment_analysis(code, db_provider=get_db)

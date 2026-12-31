"""统一成本模型服务：回测/执行/绩效共享同一口径。"""

from __future__ import annotations

import math
from typing import Any


def _to_float(v: Any, default: float | None = 0.0) -> float | None:
    try:
        if v is None:
            return float(default) if default is not None else None
        parsed = float(v)
        if not math.isfinite(parsed):
            return float(default) if default is not None else None
        return parsed
    except Exception:
        return float(default) if default is not None else None


# 模式默认值：execution 模式考虑滑点与市场冲击，backtest 模式默认为零
_MODE_DEFAULTS: dict[str, dict[str, float]] = {
    "execution": {"slippage_bps": 5.0, "market_impact_bps": 3.0},
    "backtest": {"slippage_bps": 0.0, "market_impact_bps": 0.0},
}


def resolve_cost_assumptions(kwargs: dict, *, default_mode: str) -> dict:
    """解析统一成本参数，兼容历史字段名。

    default_mode 决定未显式传入时的滑点/冲击默认值：
    - "execution": slippage_bps=5.0, market_impact_bps=3.0
    - "backtest":  slippage_bps=0.0, market_impact_bps=0.0
    """
    mode_defaults = _MODE_DEFAULTS.get(default_mode, {})
    commission_rate = _to_float(kwargs.get("commission_rate", kwargs.get("commission", 0.0003)), 0.0003)

    # slippage: 优先 slippage_bps → 兼容 slippage(rate) → 模式默认值
    slippage_bps = _to_float(kwargs.get("slippage_bps"), None)
    if kwargs.get("slippage_bps") is not None and slippage_bps is None:
        slippage_bps = mode_defaults.get("slippage_bps", 0.0)
    if slippage_bps is None:
        slippage_raw = kwargs.get("slippage")
        if slippage_raw is not None:
            slippage_bps = _to_float(slippage_raw, 0.0) * 10000.0
        else:
            slippage_bps = mode_defaults.get("slippage_bps", 0.0)

    # market_impact: 显式传入 → 模式默认值
    market_impact_raw = kwargs.get("market_impact_bps")
    if market_impact_raw is not None:
        market_impact_bps = _to_float(market_impact_raw, 0.0)
    else:
        market_impact_bps = mode_defaults.get("market_impact_bps", 0.0)

    return {
        "reference_price": _to_float(kwargs.get("reference_price", 0.0), 0.0),
        "commission_rate": max(0.0, commission_rate),
        "slippage_bps": max(0.0, slippage_bps),
        "market_impact_bps": max(0.0, market_impact_bps),
        "rebalance_frequency": str(kwargs.get("rebalance_frequency", default_mode) or default_mode),
    }


def build_cost_model(kwargs: dict, *, notional: float, default_mode: str, reference_price_fallback: float = 0.0) -> dict:
    """构建统一成本模型。"""
    assumptions = resolve_cost_assumptions(kwargs, default_mode=default_mode)
    if assumptions["reference_price"] <= 0 and reference_price_fallback > 0:
        assumptions["reference_price"] = float(reference_price_fallback)

    notional = max(0.0, _to_float(notional, 0.0))
    commission = notional * assumptions["commission_rate"]
    slippage = notional * (assumptions["slippage_bps"] / 10000.0)
    market_impact = notional * (assumptions["market_impact_bps"] / 10000.0)

    return {
        "assumptions": assumptions,
        "estimated": {
            "notional": float(notional),
            "commission": float(commission),
            "slippage": float(slippage),
            "market_impact": float(market_impact),
            "total": float(commission + slippage + market_impact),
        },
    }


def effective_cost_rate(cost_model: dict, *, fallback_commission: float = 0.0, fallback_slippage: float = 0.0) -> float:
    """给回测引擎提供统一费率输入。"""
    try:
        assumptions = cost_model.get("assumptions", {}) if isinstance(cost_model, dict) else {}
        c = _to_float(assumptions.get("commission_rate", fallback_commission), fallback_commission)
        s = _to_float(assumptions.get("slippage_bps"), None)
        if s is None:
            s_rate = _to_float(fallback_slippage, 0.0)
        else:
            s_rate = s / 10000.0
        impact_rate = _to_float(assumptions.get("market_impact_bps", 0.0), 0.0) / 10000.0
        return float(max(0.0, c + s_rate + impact_rate))
    except Exception:
        return float(max(0.0, _to_float(fallback_commission, 0.0) + _to_float(fallback_slippage, 0.0)))


def build_capacity_sensitivity_report(
    scenarios: list[dict[str, Any]],
    *,
    cost_inputs: dict[str, Any] | None,
    shared_cash: float | None = None,
    max_participation_rate: float | None = None,
    concentration_limits: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Return auditable size/capacity/cost and concentration sensitivity.

    Each scenario contains order rows with ``notional``, ``adv_notional``,
    ``sector`` and optional ``style``/``strategy_id``. Fee fields are accepted
    only when explicitly supplied. Missing market-specific assumptions remain
    unknown and prevent a claim that the scenario is executable.
    """
    required_costs = ("commission_rate", "minimum_commission", "stamp_tax_rate",
                      "transfer_fee_rate", "spread_bps", "impact_bps")
    missing_costs = [key for key in required_costs if cost_inputs is None or cost_inputs.get(key) is None]
    costs_known = not missing_costs
    inputs = cost_inputs or {}
    limits = dict(concentration_limits or {})
    report_rows: list[dict[str, Any]] = []
    for scenario in scenarios or []:
        orders = list(scenario.get("orders") or [])
        total_notional = sum(max(0.0, _to_float(order.get("notional"), 0.0) or 0.0) for order in orders)
        total_cost = 0.0
        by_sector: dict[str, float] = {}
        by_style: dict[str, float] = {}
        order_rows: list[dict[str, Any]] = []
        capacity_blocked = False
        for order in orders:
            notional = max(0.0, _to_float(order.get("notional"), 0.0) or 0.0)
            adv = _to_float(order.get("adv_notional"), None)
            participation = notional / adv if adv is not None and adv > 0 else None
            within_capacity = (participation is not None and max_participation_rate is not None
                               and participation <= float(max_participation_rate))
            capacity_blocked = capacity_blocked or not within_capacity
            side = str(order.get("side") or "buy").lower()
            commission = max(float(inputs.get("minimum_commission") or 0.0), notional * float(inputs.get("commission_rate") or 0.0)) if costs_known else None
            stamp_tax = notional * float(inputs.get("stamp_tax_rate") or 0.0) if costs_known and side == "sell" else (0.0 if costs_known else None)
            transfer_fee = notional * float(inputs.get("transfer_fee_rate") or 0.0) if costs_known else None
            spread = notional * float(inputs.get("spread_bps") or 0.0) / 10000.0 if costs_known else None
            impact = notional * float(inputs.get("impact_bps") or 0.0) / 10000.0 if costs_known else None
            order_cost = sum(value or 0.0 for value in (commission, stamp_tax, transfer_fee, spread, impact)) if costs_known else None
            if order_cost is not None:
                total_cost += order_cost
            sector = str(order.get("sector") or "unknown")
            style = str(order.get("style") or "unknown")
            by_sector[sector] = by_sector.get(sector, 0.0) + notional
            by_style[style] = by_style.get(style, 0.0) + notional
            order_rows.append({
                "strategy_id": order.get("strategy_id"), "notional": notional,
                "participation_rate": participation, "within_capacity": within_capacity,
                "costs": {"commission": commission, "stamp_tax": stamp_tax,
                           "transfer_fee": transfer_fee, "spread": spread, "impact": impact, "total": order_cost},
            })
        cash_ok = shared_cash is not None and total_notional <= max(0.0, float(shared_cash))
        sector_shares = {key: value / total_notional for key, value in by_sector.items()} if total_notional else {}
        style_shares = {key: value / total_notional for key, value in by_style.items()} if total_notional else {}
        concentration_breaches = {
            key: share for key, share in {**{f"sector:{k}": v for k, v in sector_shares.items()},
                                         **{f"style:{k}": v for k, v in style_shares.items()}}.items()
            if key in limits and share > float(limits[key])
        }
        report_rows.append({
            "name": scenario.get("name"), "total_notional": total_notional,
            "estimated_cost": total_cost if costs_known else None,
            "cost_status": "estimated" if costs_known else "unknown",
            "missing_cost_inputs": missing_costs, "orders": order_rows,
            "cash_status": "within_cash" if cash_ok else ("insufficient_cash" if shared_cash is not None else "unknown"),
            "capacity_status": "blocked" if capacity_blocked else "within_capacity",
            "sector_shares": sector_shares, "style_shares": style_shares,
            "concentration_breaches": concentration_breaches,
        })
    return {
        "method": "explicit-fee-and-adv-sensitivity-v1",
        "scenarios": report_rows,
        "shared_cash": shared_cash,
        "max_participation_rate": max_participation_rate,
        "cost_inputs_status": "known" if costs_known else "unknown",
    }

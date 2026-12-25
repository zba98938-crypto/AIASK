"""Execution costs, capacity penalties and audit fields shared by both engines."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

import numpy as np

from aiask_quant_core.slippage import SlippageCalculator

from .utils import _compute_slippage_rate, _resolve_slippage_model
from .validation import TradingRules, _resolve_market_ruleset, _safe_float

_ARRIVAL_PRICE_POLICY_BPS = {
    "close_proxy": 1.0,
    "close": 1.0,
    "same_close_proxy": 1.2,
    "twap_proxy": 1.2,
    "twap": 1.2,
    "vwap_proxy": 0.8,
    "vwap": 0.8,
    "next_open_proxy": 2.0,
    "next_open": 2.0,
    "event_open_proxy": 2.5,
}
_CAPACITY_BUCKET_BPS = {
    "mega": -2.0,
    "large": 0.0,
    "mid": 2.0,
    "small": 5.0,
    "micro": 8.0,
}
_POSITION_ASSUMPTION_PCT = {
    "single_name_full_notional": 1.0,
    "single_name": 1.0,
    "equal_weight_proxy": 0.2,
    "equal_weight": 0.2,
    "half_notional": 0.5,
}


def _resolve_position_pct(args: Dict[str, Any]) -> float:
    explicit_max_position = _safe_float(args.get("max_position_pct"), 0.0)
    if explicit_max_position > 0:
        return max(0.01, min(explicit_max_position, 1.0))

    position_assumption = str(args.get("position_assumption") or "").strip().lower()
    target_weight_scheme = str(args.get("target_weight_scheme") or "").strip().lower()
    if position_assumption in _POSITION_ASSUMPTION_PCT:
        return _POSITION_ASSUMPTION_PCT[position_assumption]
    if target_weight_scheme in _POSITION_ASSUMPTION_PCT:
        return _POSITION_ASSUMPTION_PCT[target_weight_scheme]
    return 1.0


def _estimate_capacity_penalty_bps(
    args: Dict[str, Any],
    *,
    actual_participation_rate: float,
    adv_utilization: Optional[float],
) -> float:
    capacity_bps = 0.0
    if actual_participation_rate > 0:
        capacity_bps += min(45.0, actual_participation_rate * 2500.0)
    if adv_utilization is not None and adv_utilization > 1.0:
        capacity_bps += min(60.0, (adv_utilization - 1.0) * 25.0)
    capacity_bucket = str(args.get("capacity_bucket") or "").strip().lower()
    if capacity_bucket:
        capacity_bps += _CAPACITY_BUCKET_BPS.get(capacity_bucket, 0.0)
    return max(0.0, capacity_bps)


def arrival_cost(args: dict[str, Any]) -> tuple[str, float]:
    arrival_policy = str(args.get("arrival_price_policy") or "next_open_proxy").strip().lower()
    arrival_bps = _ARRIVAL_PRICE_POLICY_BPS.get(arrival_policy)
    if arrival_bps is None:
        arrival_bps = 2.0 if "open" in arrival_policy else 1.0
    return arrival_policy, arrival_bps


def _estimate_implementation_shortfall(
    payload: Dict[str, Any],
    args: Dict[str, Any],
    *,
    closes: Optional[np.ndarray] = None,
    volumes: Optional[np.ndarray] = None,
    explicit_slippage_rate: float = 0.0,
    model_slippage_rate: float = 0.0,
    market_impact_bps: float = 0.0,
) -> tuple[float, str, Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    price_arr = np.asarray(closes if closes is not None else [], dtype=float)
    volume_arr = np.asarray(volumes if volumes is not None else [], dtype=float)
    positive_prices = price_arr[np.isfinite(price_arr) & (price_arr > 0)]
    positive_volumes = volume_arr[np.isfinite(volume_arr) & (volume_arr > 0)]

    average_price = float(np.mean(positive_prices)) if positive_prices.size else 0.0
    average_volume_20 = float(np.mean(positive_volumes[-20:])) if positive_volumes.size else 0.0
    initial_capital = _safe_float(args.get("initial_capital"), 100000.0)
    position_pct = _resolve_position_pct(args)
    estimated_order_notional = max(0.0, initial_capital * position_pct)
    estimated_order_shares = estimated_order_notional / average_price if average_price > 0 else 0.0

    estimated_participation_rate = estimated_order_shares / average_volume_20 if average_volume_20 > 0 else 0.0
    configured_participation_rate = _safe_float(args.get("capacity_participation_rate"), 0.0)
    effective_participation_rate = max(estimated_participation_rate, configured_participation_rate)
    adv_ratio_limit = _safe_float(args.get("adv_ratio_limit"), 0.0)
    adv_utilization = (effective_participation_rate / adv_ratio_limit) if adv_ratio_limit > 0 else None

    arrival_policy, arrival_bps = arrival_cost(args)

    effective_slippage_bps = (
        max(0.0, explicit_slippage_rate if explicit_slippage_rate > 0 else model_slippage_rate) * 10000.0
    )
    tradability_filter = bool(args.get("tradability_filter", False) or payload.get("tradability_filter"))
    total_days = int(payload.get("total_days") or len(price_arr) or 0)
    if total_days and payload.get("tradable_days") is not None:
        tradable_days = int(payload.get("tradable_days") or 0)
    elif total_days:
        tradable_days = int(np.sum(volume_arr > 0)) if volume_arr.size else total_days
    else:
        tradable_days = 0
    tradable_ratio = (tradable_days / total_days) if total_days else 1.0

    tradability_bps = 0.0
    if tradability_filter:
        tradability_bps += max(0.0, (0.98 - tradable_ratio) * 150.0)
    elif tradable_ratio < 0.95:
        tradability_bps += max(0.0, (0.95 - tradable_ratio) * 60.0)
    if average_volume_20 <= 0:
        tradability_bps = max(tradability_bps, 12.0)

    capacity_bps = _estimate_capacity_penalty_bps(
        args, actual_participation_rate=effective_participation_rate, adv_utilization=adv_utilization
    )
    capacity_bucket = str(args.get("capacity_bucket") or "").strip().lower()

    estimated_total_bps = (
        effective_slippage_bps + max(0.0, market_impact_bps) + arrival_bps + tradability_bps + capacity_bps
    )
    explicit_override = _safe_float(args.get("implementation_shortfall_proxy"), 0.0)
    if explicit_override > 0:
        source = "explicit_input"
        final_total_bps = explicit_override
    else:
        source = "estimated"
        final_total_bps = estimated_total_bps

    components = {
        "override_input_bps": round(explicit_override, 4) if explicit_override > 0 else None,
        "estimated_total_bps": round(estimated_total_bps, 4),
        "effective_total_bps": round(final_total_bps, 4),
        "effective_slippage_bps": round(effective_slippage_bps, 4),
        "market_impact_bps": round(max(0.0, market_impact_bps), 4),
        "arrival_bps": round(arrival_bps, 4),
        "tradability_bps": round(tradability_bps, 4),
        "capacity_bps": round(capacity_bps, 4),
        "arrival_price_policy": arrival_policy,
    }
    tradability_summary = {
        "tradability_filter": tradability_filter,
        "tradable_days": tradable_days if total_days else None,
        "total_days": total_days or None,
        "tradable_ratio": round(tradable_ratio, 4) if total_days else None,
        "tradability_penalty_bps": round(tradability_bps, 4),
    }
    capacity_summary = {
        "capacity_participation_rate": round(configured_participation_rate, 6)
        if configured_participation_rate
        else None,
        "adv_ratio_limit": round(adv_ratio_limit, 6) if adv_ratio_limit else None,
        "average_volume_20": round(average_volume_20, 4) if average_volume_20 > 0 else None,
        "capacity_bucket": capacity_bucket or None,
        "estimated_position_pct": round(position_pct, 4),
        "estimated_order_notional": round(estimated_order_notional, 4),
        "estimated_order_shares": round(estimated_order_shares, 4) if estimated_order_shares > 0 else None,
        "estimated_participation_rate": round(estimated_participation_rate, 6)
        if estimated_participation_rate > 0
        else 0.0,
        "effective_participation_rate": round(effective_participation_rate, 6)
        if effective_participation_rate > 0
        else 0.0,
        "adv_utilization": round(adv_utilization, 4) if adv_utilization is not None else None,
        "capacity_penalty_bps": round(capacity_bps, 4),
    }
    return round(final_total_bps, 4), source, components, tradability_summary, capacity_summary


def _attach_execution_audit(
    payload: Dict[str, Any],
    params: Optional[Dict[str, Any]] = None,
    *,
    closes: Optional[np.ndarray] = None,
    volumes: Optional[np.ndarray] = None,
) -> None:
    args = dict(params or {})
    explicit_commission = _safe_float(args.get("commission", 0.0003), 0.0)
    explicit_slippage = _safe_float(args.get("slippage", 0.0), 0.0)
    model_slippage = (
        _compute_slippage_rate(
            np.asarray(closes if closes is not None else [], dtype=float),
            np.asarray(volumes if volumes is not None else [], dtype=float),
            args,
            0.0,
        )
        if closes is not None and volumes is not None
        else 0.0
    )
    market_impact_bps = _safe_float(args.get("market_impact_bps", 0.0), 0.0)
    (
        implementation_shortfall_proxy,
        implementation_source,
        shortfall_components,
        tradability_summary,
        capacity_summary,
    ) = _estimate_implementation_shortfall(
        payload,
        args,
        closes=closes,
        volumes=volumes,
        explicit_slippage_rate=explicit_slippage,
        model_slippage_rate=model_slippage,
        market_impact_bps=market_impact_bps,
    )
    position_assumption = (
        str(
            args.get("position_assumption")
            or (
                "equal_weight_proxy"
                if str(args.get("target_weight_scheme") or "").strip().lower() == "equal_weight"
                else "single_name_full_notional"
            )
        ).strip()
        or "single_name_full_notional"
    )
    market_ruleset = _resolve_market_ruleset(args)
    rules = TradingRules.from_params(args)
    sell_tax_rate, min_trade_lot, t_plus_one = rules.sell_tax_rate, rules.lot_size, rules.t_plus_one

    payload["cost_assumptions"] = {
        "commission_rate": round(explicit_commission, 8),
        "slippage_rate": round(explicit_slippage if explicit_slippage > 0 else model_slippage, 8),
        "slippage_model": args.get("slippage_model"),
        "arrival_price_policy": str(args.get("arrival_price_policy") or "next_open_proxy"),
        "market_impact_bps": round(market_impact_bps, 4),
        "implementation_shortfall_proxy": round(implementation_shortfall_proxy, 4),
        "implementation_shortfall_model_source": implementation_source,
        "market_ruleset": market_ruleset or None,
        "sell_tax_rate": round(sell_tax_rate, 6),
        "min_trade_lot": int(min_trade_lot),
        "t_plus_one": bool(t_plus_one),
    }
    payload["explicit_cost_breakdown"] = {
        "commission_rate": round(explicit_commission, 8),
        "sell_tax_rate": round(sell_tax_rate, 6),
    }
    payload["implicit_cost_breakdown"] = {
        "slippage_rate": round(explicit_slippage if explicit_slippage > 0 else model_slippage, 8),
        "market_impact_bps": round(market_impact_bps, 4),
        "implementation_shortfall_proxy": round(implementation_shortfall_proxy, 4),
        "implementation_shortfall_model_source": implementation_source,
        "market_ruleset": market_ruleset or None,
    }
    payload["implementation_shortfall_proxy"] = round(implementation_shortfall_proxy, 4)
    payload["implementation_shortfall_model_source"] = implementation_source
    payload["implementation_shortfall_components"] = shortfall_components
    payload["tradability_summary"] = tradability_summary
    payload["capacity_summary"] = capacity_summary
    payload["position_assumption"] = position_assumption
    payload["market_ruleset"] = market_ruleset or None
    payload["sell_tax_rate"] = round(sell_tax_rate, 6)
    payload["min_trade_lot"] = int(min_trade_lot)
    payload["t_plus_one"] = bool(t_plus_one)


def slippage_calculator(model: Any) -> SlippageCalculator | None:
    if model:
        normalized = str(model).strip().lower()
        if normalized in {"fixed", "volume_based", "market_impact"}:
            return SlippageCalculator(model_type=_resolve_slippage_model(normalized))
    return None


@dataclass(frozen=True)
class FillPrice:
    """Net price and inputs for reporting charges on the settled share count."""

    net: float
    market: float
    commission: float
    tax: float
    impact: float

    def fees(self, shares: int) -> dict[str, float]:
        return {
            "commission": float(shares * self.market * self.commission),
            "sell_tax": float(shares * self.market * self.tax) if self.tax else 0.0,
            "slippage_and_impact": float(shares * self.market * self.impact),
        }


@dataclass(frozen=True)
class ExecutionCosts:
    commission: float
    sell_tax: float
    per_side_rate: float
    calculator: SlippageCalculator | None

    @classmethod
    def from_market(
        cls,
        args: dict[str, Any],
        context: dict[str, Any],
        closes: np.ndarray,
        volumes: np.ndarray,
        *,
        commission: float,
        sell_tax: float,
        calculator: SlippageCalculator | None,
    ) -> ExecutionCosts:
        _, _, components, _, _ = _estimate_implementation_shortfall(
            context,
            args,
            closes=closes,
            volumes=volumes,
            explicit_slippage_rate=_safe_float(args.get("slippage", 0.0), 0.0),
            model_slippage_rate=_compute_slippage_rate(closes, volumes, args, 0.0),
            market_impact_bps=_safe_float(args.get("market_impact_bps", 0.0), 0.0),
        )
        # Model slippage is applied to each fill, so omit it from the base rate.
        base_bps = 0.0 if calculator is not None else float(components.get("effective_slippage_bps") or 0.0)
        return cls(commission, sell_tax, max(0.0, base_bps / 10000.0), calculator)

    def estimated_buy_price(self, price: float) -> float:
        return price * (1 + self.commission + self.per_side_rate)

    def quote(self, price: float, volumes: np.ndarray, index: int, fill: dict[str, Any], *, is_buy: bool) -> FillPrice:
        impact = max(self.per_side_rate, float(fill.get("execution_penalty_bps") or 0.0) / 10000.0 / 2.0)
        if self.calculator is not None:
            slip = self.calculator.calculate(
                price=price,
                volume=float(volumes[index]) if index < len(volumes) else 0.0,
                order_size=float(fill["filled_shares"]),
                is_buy=is_buy,
            )
            price = float(slip.get("execution_price", price))

        if is_buy:
            net = price * (1 + self.commission + impact)
        else:
            net = max(0.0, price * (1 - self.commission - impact - self.sell_tax))
        return FillPrice(net, price, self.commission, 0.0 if is_buy else self.sell_tax, impact)

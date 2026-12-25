"""Shared-cash backtesting on the common trading calendar."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

from ._engine_support import _build_strategy_masks, _finalize_backtest_payload
from .costs import ExecutionCosts, slippage_calculator
from .execution import (
    ExecutionStats,
    _resolve_order_fill,
    _round_down_lot,
    fill_quantities,
    reduction_quantity,
    trade_time,
)
from .metrics import _summarize_portfolio_equity
from .validation import InvalidHistory, TradingRules, _build_tradability_mask, _safe_float, portfolio_history


def _normalize_portfolio_weight_scheme(params: Optional[Dict[str, Any]], code_count: int) -> str:
    args = dict(params or {})
    scheme = str(args.get("target_weight_scheme") or "").strip().lower()
    if scheme in {"equal", "equal_weight_proxy"}:
        return "equal_weight"
    if scheme == "target_weight_map":
        return "target_weight_map"
    if scheme in {"single_name", "single_name_full_notional"}:
        return "single_name"
    return "equal_weight" if code_count > 1 else "single_name"


def _resolve_portfolio_weights(codes: List[str], params: Optional[Dict[str, Any]]) -> tuple[dict[str, float], str, str]:
    normalized_codes = [str(code or "").strip() for code in list(codes or []) if str(code or "").strip()]
    if not normalized_codes:
        return {}, "single_name", "single_name"

    args = dict(params or {})
    scheme = _normalize_portfolio_weight_scheme(args, len(normalized_codes))
    allocation_mode = "equal_weight"
    weights: dict[str, float] = {}

    if scheme == "single_name":
        weights = {normalized_codes[0]: 1.0}
        allocation_mode = "single_name"
    elif scheme == "target_weight_map":
        raw_map = dict(args.get("target_weight_map") or {})
        for code in normalized_codes:
            try:
                value = float(raw_map.get(code, 0.0) or 0.0)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                weights[code] = value
        total = float(sum(weights.values()))
        if total > 0:
            weights = {code: float(value) / total for code, value in weights.items()}
            allocation_mode = "target_weight_map"
        else:
            scheme = "equal_weight"

    if scheme == "equal_weight":
        equal_weight = 1.0 / float(len(normalized_codes))
        weights = {code: equal_weight for code in normalized_codes}
        allocation_mode = "equal_weight"

    max_position_pct = _safe_float(args.get("max_position_pct"), 0.0)
    if max_position_pct > 0:
        weights = {code: min(weight, max_position_pct) for code, weight in weights.items() if weight > 0}
        total = float(sum(weights.values()))
        if total > 1.0 and total > 0:
            weights = {code: float(value) / total for code, value in weights.items()}
    return weights, scheme, allocation_mode


def _build_buy_and_hold_masks(length: int) -> tuple[np.ndarray, np.ndarray]:
    entry = np.zeros(length, dtype=bool)
    exit_ = np.zeros(length, dtype=bool)
    if length >= 2:
        entry[0] = True
        exit_[length - 2] = True
    return entry, exit_


def _build_portfolio_strategy_masks(
    strategy: str,
    klines: List[Dict[str, Any]],
    closes: np.ndarray,
    volumes: np.ndarray,
    params: Dict[str, Any],
) -> Optional[Tuple[np.ndarray, np.ndarray, Optional[List[Dict[str, Any]]]]]:
    normalized_strategy = str(strategy or "").strip().lower()
    if normalized_strategy == "buy_and_hold":
        entry, exit_ = _build_buy_and_hold_masks(len(closes))
        return entry, exit_, None

    from .strategy_registry import StrategyRegistry as _Reg

    inst, _execution_semantic_mode = _Reg.create_runtime_strategy(normalized_strategy, params)
    if inst is not None:
        signal_events = None
        if hasattr(inst, "generate_signal_events_from_klines"):
            signal_events = inst.generate_signal_events_from_klines(klines)
        elif hasattr(inst, "generate_signal_events"):
            signal_events = inst.generate_signal_events(closes, volumes)
        if hasattr(inst, "generate_entry_exit_masks_from_klines"):
            entry_mask, exit_mask = inst.generate_entry_exit_masks_from_klines(klines)
        else:
            entry_mask, exit_mask = inst.generate_entry_exit_masks(closes, volumes)
        return entry_mask, exit_mask, signal_events

    masks = _build_strategy_masks(normalized_strategy, closes, params, volumes=volumes, klines=klines)
    if masks is not None:
        return masks[0], masks[1], None

    return None


@dataclass
class _Instrument:
    code: str
    weight: float
    rows: list[dict[str, Any]]
    closes: np.ndarray
    volumes: np.ndarray
    tradable: np.ndarray | None
    entries: np.ndarray
    exits: np.ndarray
    events: list[dict[str, Any]]

    def reduction(self, index: int) -> dict[str, Any] | None:
        for event in self.events:
            if (
                int(event.get("index") or -1) == index
                and int(event.get("signal") or 0) < 0
                and str(event.get("action") or "").strip().lower() == "reduce"
            ):
                return event
        return None


@dataclass
class _Position:
    shares: int = 0
    cost_basis: float = 0.0
    entry_index: int = -1
    pending_exit: bool = False
    realized_profit: float = 0.0


def _instrument(
    code: str, weight: float, rows: list[dict[str, Any]], length: int, strategy: str, args: dict[str, Any]
) -> _Instrument:
    closes = np.array([float(item.get("close", 0.0) or 0.0) for item in rows], dtype=float)
    volumes = np.array([float(item.get("volume", 0.0) or 0.0) for item in rows], dtype=float)
    if closes.size != length or np.count_nonzero(closes > 0) < 3:
        raise InvalidHistory(f"Insufficient aligned kline data for {code}")

    tradable = None
    if bool(args.get("tradability_filter", False)):
        tradable = _build_tradability_mask(closes, volumes, code=code, is_st=bool(args.get("is_st", False)))
    masks = _build_portfolio_strategy_masks(strategy, rows, closes, volumes, args)
    if masks is None:
        raise InvalidHistory(f"Insufficient data for strategy signals on {code}")
    entries, exits, events = masks
    return _Instrument(code, weight, rows, closes, volumes, tradable, entries, exits, list(events or []))


class _SharedCash:
    def __init__(
        self,
        instruments: list[_Instrument],
        initial: float,
        args: dict[str, Any],
        rules: TradingRules,
        costs: ExecutionCosts,
        *,
        return_trades: bool,
    ):
        self.instruments = instruments
        self.entry_order = sorted(instruments, key=lambda item: (-item.weight, item.code))
        self.initial = initial
        self.args = args
        self.rules = rules
        self.costs = costs
        self.details = return_trades
        self.cash = float(initial)
        self.positions = {instrument.code: _Position() for instrument in instruments}
        length = len(instruments[0].closes)
        self.equity = np.full(length, float(initial), dtype=np.float64)
        self.cash_curve = np.full(length, float(initial), dtype=np.float64)
        self.exposure = np.zeros(length, dtype=np.float64)
        self.trades: list[dict[str, Any]] = []
        self.fills: list[dict[str, Any]] = []
        self.executed_codes: set[str] = set()
        self.stats = ExecutionStats()
        self.holding_periods: list[int] = []
        self.completed = 0
        self.wins = 0

    def run(self) -> None:
        last = len(self.equity) - 1
        for signal_index in range(last):
            index = signal_index + 1
            # Release cash in component order, size all buys on one snapshot,
            # then spend in descending target-weight order with code as tie-break.
            for item in self.instruments:
                self._try_exit(item, signal_index)
            before_entry = self.cash
            for item in self.instruments:
                shares = self.positions[item.code].shares
                if shares > 0:
                    before_entry += float(shares) * float(item.closes[signal_index])
            for item in self.entry_order:
                self._try_entry(item, index, before_entry)

            # shared_cash_v1 marks at the signal close after next-close fills.
            # Single-name replay has a different daily accounting convention.
            self._mark(signal_index)

        for item in self.instruments:
            if self.positions[item.code].shares > 0:
                self._sell(item, last, final=True)
        self._mark(last)

    def _mark(self, index: int) -> None:
        gross = sum(float(self.positions[item.code].shares) * float(item.closes[index]) for item in self.instruments)
        value = self.cash + gross
        self.equity[index] = value
        self.cash_curve[index] = self.cash
        self.exposure[index] = gross / value if value > 0 else 0.0

    def _fill(self, item: _Instrument, index: int, quantity: int) -> dict[str, Any]:
        return _resolve_order_fill(
            quantity,
            index=index,
            volumes=item.volumes,
            tradability_mask=item.tradable,
            lot_size=self.rules.lot_size,
            args=self.args,
        )

    def _record(
        self,
        item: _Instrument,
        index: int,
        signal: int,
        fill: dict[str, Any],
        *,
        price: float | None = None,
        profit: float | None = None,
        holding_days: int | None = None,
        action: str | None = None,
        reason: str | None = None,
    ) -> None:
        self.stats.record(fill)
        if not self.details:
            return
        shares = int(fill.get("filled_shares") or 0)
        base = {"code": item.code, "index": int(index), "time": trade_time(item.rows, index)}
        if shares > 0:
            trade = {**base, "price": float(price), "signal": signal}
            if action is not None:
                trade.update(action=action, reason=reason)
            trade.update(shares=shares, profit=float(profit))
            if holding_days is not None:
                trade["holding_days"] = holding_days
            self.trades.append(trade)
        self.fills.append(
            {
                **base,
                "signal": int(signal),
                "price": None if price is None else float(price),
                **fill_quantities(fill, shares),
                "profit": None if profit is None else float(profit),
                "holding_days": None if holding_days is None else int(holding_days),
            }
        )

    def _try_exit(self, item: _Instrument, signal_index: int) -> None:
        position = self.positions[item.code]
        reduction = item.reduction(signal_index)
        if position.shares <= 0 or not (
            bool(item.exits[signal_index]) or position.pending_exit or reduction is not None
        ):
            return
        index = signal_index + 1
        if self.rules.t_plus_one and position.entry_index >= 0 and index <= position.entry_index:
            return
        position.pending_exit = True
        self._sell(item, index, reduction=reduction)

    def _sell(
        self, item: _Instrument, index: int, *, reduction: dict[str, Any] | None = None, final: bool = False
    ) -> None:
        position = self.positions[item.code]
        requested = position.shares
        if reduction is not None:
            requested = reduction_quantity(position.shares, float(reduction.get("units") or 0.0), self.rules.lot_size)
        fill = self._fill(item, index, requested)
        shares = int(fill.get("filled_shares") or 0)
        if shares <= 0:
            self._record(item, index, -1, fill)
            return

        price = self.costs.quote(float(item.closes[index]), item.volumes, index, fill, is_buy=False).net
        revenue = float(shares) * price
        average_cost = float(position.cost_basis) / float(position.shares)
        profit = float(revenue - average_cost * float(shares))
        self.stats.settle(fill, revenue)
        self.cash += revenue
        position.shares = max(0, position.shares - shares)
        position.cost_basis = average_cost * float(position.shares)
        position.realized_profit = float(position.realized_profit + profit)
        holding_days = max(1, index - position.entry_index) if position.entry_index >= 0 else 0
        self._record(
            item,
            index,
            -1,
            fill,
            price=price,
            profit=profit,
            holding_days=holding_days,
            action=None if final else ("reduce" if reduction is not None else "exit"),
            reason=(reduction or {}).get("reason"),
        )
        if reduction is not None and position.shares > 0:
            position.pending_exit = False
        if position.shares <= 0:
            if position.realized_profit > 0:
                self.wins += 1
            if position.entry_index >= 0:
                self.holding_periods.append(holding_days)
            self.completed += 1
            self.positions[item.code] = _Position()

    def _try_entry(self, item: _Instrument, index: int, before_entry: float) -> None:
        if self.positions[item.code].shares > 0 or not bool(item.entries[index - 1]):
            return
        if item.tradable is not None and not (item.tradable[index - 1] and item.tradable[index]):
            return
        target = max(0.0, before_entry * item.weight)
        if target <= 0 or self.cash <= 0:
            return
        price = float(item.closes[index])
        estimate = self.costs.estimated_buy_price(price)
        if estimate <= 0:
            return
        requested = _round_down_lot(int(min(self.cash, target) / estimate), self.rules.lot_size)
        if requested <= 0:
            return
        fill = self._fill(item, index, requested)
        if int(fill.get("filled_shares") or 0) <= 0:
            self._record(item, index, 1, fill)
            return

        price = self.costs.quote(price, item.volumes, index, fill, is_buy=True).net
        if price <= 0:
            return
        available = int(fill["filled_shares"])
        shares = _round_down_lot(int(min(self.cash / price, float(available))), self.rules.lot_size)
        if shares < available:
            fill.update(
                filled_shares=int(shares),
                rejected_shares=max(0, requested - shares),
                blocked_reason="cash_insufficient_after_slippage",
                partial_fill=shares > 0,
            )
        if shares <= 0:
            self._record(item, index, 1, fill)
            return

        trade_cost = float(shares) * price
        self.cash -= trade_cost
        self.positions[item.code] = _Position(shares, trade_cost, index)
        self.stats.settle(fill, trade_cost)
        self.executed_codes.add(item.code)
        self._record(item, index, 1, fill, price=price, profit=0.0)

    def payload(self, strategy: str, scheme: str, allocation: str) -> dict[str, Any]:
        capital, total_return, drawdown, sharpe = _summarize_portfolio_equity(self.equity, self.initial)
        summary = self.stats.summary()
        payload = {
            "strategy": strategy,
            "portfolio_mode": "shared_cash",
            "portfolio_engine_version": "shared_cash_v1",
            "component_count": len(self.instruments),
            "component_codes": [item.code for item in self.instruments],
            "allocation_mode": allocation,
            "allocation_weights": {item.code: round(item.weight, 6) for item in self.instruments},
            "requested_weight_scheme": scheme,
            "executed_component_codes": sorted(self.executed_codes),
            "initial_capital": float(self.initial),
            "final_capital": float(capital),
            "total_return": float(total_return),
            "max_drawdown": float(drawdown),
            "sharpe_ratio": float(sharpe),
            "trades_count": len(self.trades) if self.details else summary["filled_order_count"],
            "win_rate": float(self.wins / self.completed) if self.completed > 0 else 0.0,
            "avg_holding_days": float(np.mean(self.holding_periods)) if self.holding_periods else 0.0,
            "turnover_proxy": float(self.stats.notional / self.initial) if self.initial > 0 else 0.0,
            "cash_curve": self.cash_curve.astype(float, copy=False).tolist(),
            "gross_exposure_curve": self.exposure.astype(float, copy=False).tolist(),
            "net_exposure_curve": self.exposure.astype(float, copy=False).tolist(),
            "execution_summary": summary,
            "params": self.args,
        }
        if self.details:
            payload.update(trades=list(self.trades), fills=list(self.fills))
        return payload


def _attach_portfolio_audit(payload: dict[str, Any]) -> None:
    summary = payload["execution_summary"]
    payload["tradability_summary"].update(
        failed_order_count=int(summary["failed_order_count"]),
        blocked_reason_counts=dict(summary["blocked_reason_counts"]),
    )
    payload["capacity_summary"].update(
        avg_participation_rate=summary["avg_participation_rate"],
        max_participation_rate=summary["max_participation_rate"],
        avg_adv_utilization=summary["avg_adv_utilization"],
        max_adv_utilization=summary["max_adv_utilization"],
        partial_fill_count=int(summary["partial_fill_count"]),
    )
    payload["implementation_shortfall_components"].update(
        avg_execution_penalty_bps=summary["avg_execution_penalty_bps"],
        execution_fill_rate=summary["fill_rate"],
    )
    payload["equity_curve"] = list(payload.get("equity_curve") or [])


def run_portfolio_backtest(
    market_data: Dict[str, List[Union[Dict[str, Any], Any]]],
    strategy: str = "ma_cross",
    params: Optional[Dict[str, Any]] = None,
    return_trades: bool = False,
) -> Dict[str, Any]:
    try:
        dates, aligned = portfolio_history(market_data)
    except InvalidHistory as exc:
        return exc.response

    args = dict(params or {})
    initial = float(args.get("initial_capital", 100000) or 100000)
    commission = float(args.get("commission", 0.0003) or 0.0)
    weights, scheme, allocation = _resolve_portfolio_weights(list(aligned), args)
    active = [code for code in aligned if float(weights.get(code, 0.0) or 0.0) > 0]
    if len(active) <= 1:
        return {"success": False, "error": "Portfolio backtest requires at least two weighted instruments"}

    calculator = slippage_calculator(args.get("slippage_model"))
    rules = TradingRules.from_params(args, portfolio=True)
    try:
        instruments = [
            _instrument(code, float(weights[code]), list(aligned[code]), len(dates), strategy, args) for code in active
        ]
    except InvalidHistory as exc:
        return exc.response

    tradable_days = [int(np.sum(item.tradable)) for item in instruments if item.tradable is not None]
    context = {
        "tradable_days": min(tradable_days, default=0),
        "total_days": int(len(dates)),
        "tradability_filter": bool(args.get("tradability_filter", False)),
        "alignment": "trade_date_intersection",
    }
    closes = np.average(
        np.vstack([item.closes for item in instruments]),
        axis=0,
        weights=[item.weight for item in instruments],
    )
    volumes = np.sum(np.vstack([item.volumes for item in instruments]), axis=0)
    costs = ExecutionCosts.from_market(
        args,
        context,
        closes,
        volumes,
        commission=commission,
        sell_tax=rules.sell_tax_rate,
        calculator=calculator,
    )
    portfolio = _SharedCash(instruments, initial, args, rules, costs, return_trades=return_trades)
    portfolio.run()
    payload = portfolio.payload(strategy, scheme, allocation)
    _finalize_backtest_payload(payload, portfolio.equity, params=args, closes=closes, volumes=volumes)
    _attach_portfolio_audit(payload)
    return {"success": True, "data": payload}

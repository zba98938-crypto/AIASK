"""Execute close-confirmed signals on the next session for one instrument."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

from aiask_quant_core.slippage import SlippageCalculator

from .costs import ExecutionCosts, FillPrice, _resolve_position_pct
from .execution import (
    ExecutionStats,
    _resolve_execution_price,
    _resolve_order_fill,
    _round_down_lot,
    fill_quantities,
    reduction_quantity,
    trade_time,
)
from .ledger import RoundTripLedger
from .metrics import equity_risk
from .strategy_base import StrategySignalEvent
from .validation import TradingRules


def _exit_events(
    signal_events: list[StrategySignalEvent] | None, length: int
) -> tuple[dict[int, float], dict[int, str]]:
    reductions: dict[int, float] = {}
    reasons: dict[int, str] = {}
    for event in signal_events or []:
        index = int(event.get("index") or 0)
        signal = int(event.get("signal") or 0)
        action = str(event.get("action") or "").strip().lower()
        if signal < 0 and action == "reduce":
            units = float(event.get("units") or 0.0)
            if 0 <= index < length and units > 0:
                reductions[index] = min(1.0, max(reductions.get(index, 0.0), units))
                reasons[index] = str(event.get("reason") or action)
        elif signal < 0 and action == "exit" and 0 <= index < length:
            reasons[index] = str(event.get("reason") or action)
    return reductions, reasons


class _DailyReplay:
    def __init__(
        self,
        closes: np.ndarray,
        volumes: np.ndarray,
        initial_capital: float,
        commission_rate: float,
        slippage_calc: SlippageCalculator | None,
        tradability_mask: np.ndarray | None,
        return_trades: bool,
        klines: list[dict[str, Any]] | None,
        params: dict[str, Any] | None,
        signal_events: list[StrategySignalEvent] | None,
    ):
        self.closes = closes
        self.volumes = volumes
        self.tradable = tradability_mask
        self.klines = klines
        self.args = dict(params or {})
        self.rules = TradingRules.from_params(self.args)
        self.position_pct = _resolve_position_pct(self.args)
        context = {
            "tradable_days": int(np.sum(tradability_mask))
            if tradability_mask is not None
            else int(np.sum(volumes > 0)),
            "total_days": int(len(closes)),
            "tradability_filter": tradability_mask is not None,
        }
        self.costs = ExecutionCosts.from_market(
            self.args,
            context,
            closes,
            volumes,
            commission=commission_rate,
            sell_tax=self.rules.sell_tax_rate,
            calculator=slippage_calc,
        )
        self.initial = initial_capital
        self.cash = float(initial_capital)
        self.shares = 0
        self.buy_index = -1
        self.pending_exit = False
        self.trade_count = 0
        self.equity = np.full(len(closes), float(initial_capital), dtype=np.float64)
        self.details = return_trades
        self.trades: list[dict[str, Any]] = []
        self.fills: list[dict[str, Any]] = []
        self.ledger = RoundTripLedger(klines)
        self.stats = ExecutionStats()
        self.reductions, self.reasons = _exit_events(signal_events, len(closes))
        self.start_index = max(0, int(self.args.get("trade_start_index") or 0))
        self.policy = str(self.args.get("execution_price_policy") or "next_close_legacy").strip().lower()
        self.price_source = "next_session_open" if self.policy == "next_open" else "next_bar_close_legacy"

    def run(self, entry_mask: np.ndarray, exit_mask: np.ndarray) -> dict[str, Any]:
        last = len(self.closes) - 1
        for signal_index in range(self.start_index, last):
            index = signal_index + 1
            today = self.tradable is None or bool(self.tradable[signal_index])
            tomorrow = self.tradable is None or bool(self.tradable[index])
            if entry_mask[signal_index] and self.shares == 0 and self.cash > 0 and today and tomorrow:
                if not self._enter(index):
                    self.equity[index] = self.cash
                    continue
            elif (
                (self.pending_exit or exit_mask[signal_index] or signal_index in self.reductions)
                and self.shares > 0
                and today
                and tomorrow
            ):
                if not (self.rules.t_plus_one and self.buy_index >= 0 and index <= self.buy_index):
                    self._exit(index)

            # A next-session fill must never change signal-day equity.
            self.equity[index] = self.cash + self.shares * self.closes[index]

        # Preserve the closing mark before applying any forced liquidation fees.
        self.equity[last] = self.cash + self.shares * float(self.closes[last])
        blocked_final = False
        if self.shares > 0 and bool(self.args.get("force_liquidate_at_end", True)):
            blocked_final = not self._exit(last, final=True)
        if self.ledger.current is not None:
            self.ledger.finish(last, status="open_mark_to_market", reason="backtest_ended_with_open_position")
        return self._result(last, blocked_final)

    def _price(self, index: int, signal: int) -> float | None:
        price = _resolve_execution_price(index, closes=self.closes, klines=self.klines, policy=self.policy)
        if price is None:
            reason = "missing_next_session_open"
            self.stats.record({"blocked_reason": reason})
            if self.details:
                self.fills.append(
                    {
                        "index": int(index),
                        "time": trade_time(self.klines, index),
                        "signal": signal,
                        **({"action": "exit"} if signal < 0 else {}),
                        "signal_index": int(index - 1),
                        "signal_time": trade_time(self.klines, index - 1),
                        "requested_shares": None,
                        "filled_shares": 0,
                        "rejected_shares": None,
                        "fill_ratio": 0.0,
                        "blocked_reason": reason,
                        "price_source": "next_session_open",
                    }
                )
        return price

    def _order(self, index: int, quantity: int, signal: int, *, final: bool = False) -> dict[str, Any] | None:
        fill = _resolve_order_fill(
            quantity,
            index=index,
            volumes=self.volumes,
            tradability_mask=self.tradable,
            lot_size=self.rules.lot_size,
            args=self.args,
        )
        fallback = "final_exit_blocked" if final else ("entry_blocked" if signal > 0 else "exit_blocked")
        reason = self.stats.record(fill, fallback=fallback)
        if int(fill.get("filled_shares") or 0) > 0:
            return fill

        if self.details:
            record = {"index": int(index), "time": trade_time(self.klines, index), "signal": signal}
            if signal < 0 and not final:
                record.update(
                    action="reduce" if index - 1 in self.reductions else "exit", reason=self.reasons.get(index - 1)
                )
            record.update(
                requested_shares=int(fill.get("requested_shares") or 0),
                filled_shares=0,
                rejected_shares=int(fill.get("rejected_shares") or 0),
                fill_ratio=0.0,
                blocked_reason=reason,
            )
            if not final:
                record.update(
                    price_source=self.price_source,
                    signal_index=int(index - 1),
                    signal_time=trade_time(self.klines, index - 1),
                )
            self.fills.append(record)
        if final:
            self.ledger.finish(index, status="incomplete", reason=reason)
        return None

    def _affordable_cash(self, signal_index: int) -> float:
        max_notional = max(0.0, (self.cash + self.shares * self.closes[signal_index]) * self.position_pct)
        return min(self.cash, max_notional) if max_notional > 0 else self.cash

    def _enter(self, index: int) -> bool:
        price = self._price(index, 1)
        if price is None:
            return False
        estimate = self.costs.estimated_buy_price(price)
        quantity = int(self._affordable_cash(index - 1) / estimate) if estimate > 0 else 0
        fill = self._order(index, _round_down_lot(quantity, self.rules.lot_size), 1)
        if fill is None:
            return False
        quote = self.costs.quote(price, self.volumes, index, fill, is_buy=True)
        affordable = int(self._affordable_cash(index - 1) / quote.net) if quote.net > 0 else 0
        quantity = _round_down_lot(min(affordable, int(fill["filled_shares"])), self.rules.lot_size)
        # Single-instrument summaries count the liquidity fill before the
        # final cash cap. A zero affordable lot therefore has no trade row.
        if quantity > 0:
            self.shares = quantity
            self.cash -= quantity * quote.net
            self.trade_count += 1
            self.buy_index = index
            self.pending_exit = False
            self.ledger.start(index, quantity, quote.net)
            self.stats.settle(fill, quantity * quote.net)
            if self.details:
                base = {
                    "index": int(index),
                    "time": trade_time(self.klines, index),
                    "price": float(quote.net),
                    "signal": 1,
                }
                self.trades.append({**base, "shares": int(quantity), "profit": 0.0})
                self.fills.append(
                    {
                        **base,
                        **fill_quantities(fill, quantity),
                        "price_source": self.price_source,
                        "signal_index": int(index - 1),
                        "signal_time": trade_time(self.klines, index - 1),
                        "fee_breakdown": quote.fees(quantity),
                    }
                )
        return True

    def _exit(self, index: int, *, final: bool = False) -> bool:
        self.pending_exit = True
        price = float(self.closes[index]) if final else self._price(index, -1)
        if price is None:
            return False
        reduce = not final and index - 1 in self.reductions
        requested = self.shares
        if reduce:
            requested = reduction_quantity(self.shares, self.reductions[index - 1], self.rules.lot_size)
        fill = self._order(index, requested, -1, final=final)
        if fill is None:
            return False

        quantity = int(fill["filled_shares"])
        quote = self.costs.quote(price, self.volumes, index, fill, is_buy=False)
        revenue = quantity * quote.net
        profit = revenue - (quantity * self.ledger.average_cost())
        self.cash += revenue
        self.trade_count += 1
        self.stats.settle(fill, revenue)
        action = "reduce" if reduce else "exit"
        reason = "final_exit" if final else self.reasons.get(index - 1)
        self.ledger.record_exit(index, quantity, quote.net, profit, action=action, reason=reason)
        if self.details:
            self._append_exit(index, fill, quote, profit, action, reason, final=final)
        self.shares = max(0, self.shares - quantity)
        if self.shares == 0 or final:
            self.buy_index = -1
        if self.shares == 0 or reduce:
            self.pending_exit = False
        if final and self.shares > 0:
            self.ledger.finish(index, status="incomplete", reason="final_exit_partial_fill")
        return True

    def _append_exit(
        self,
        index: int,
        fill: dict[str, Any],
        quote: FillPrice,
        profit: float,
        action: str,
        reason: str | None,
        *,
        final: bool,
    ) -> None:
        quantity = int(fill["filled_shares"])
        base = {"index": int(index), "time": trade_time(self.klines, index), "price": float(quote.net), "signal": -1}
        event = {} if final else {"action": action, "reason": reason}
        self.trades.append(
            {
                **base,
                **event,
                "shares": quantity,
                "profit": float(profit),
                "holding_days": max(1, int(index - self.buy_index)) if self.buy_index >= 0 else 0,
            }
        )
        if not final:
            base.update(
                signal_index=int(index - 1),
                signal_time=trade_time(self.klines, index - 1),
                price_source=self.price_source,
            )
        record = {**base, **event, **fill_quantities(fill, quantity)}
        if not final:
            record["fee_breakdown"] = quote.fees(quantity)
        self.fills.append(record)

    def _result(self, last: int, blocked_final: bool) -> dict[str, Any]:
        if blocked_final:
            capital = float(self.equity[last])
            peaks = np.maximum.accumulate(self.equity)
            drawdown = float(np.max((peaks - self.equity) / np.maximum(peaks, 1e-9)))
            sharpe = 0.0
        else:
            capital = float(self.cash + self.shares * float(self.closes[last]))
            drawdown, sharpe = equity_risk(self.equity, finite_only=False)
        total_return = (capital - self.initial) / self.initial if self.initial > 0 else 0.0
        win_rate, holding_days = self.ledger.metrics()
        return {
            "final_capital": capital,
            "total_return": float(total_return),
            "max_drawdown": drawdown,
            "sharpe_ratio": sharpe,
            "trades_count": self.trade_count,
            "win_rate": win_rate,
            "avg_holding_days": holding_days,
            "turnover_proxy": float(self.stats.notional / self.initial) if self.initial > 0 else 0.0,
            "equity": self.equity,
            "round_trip_positions": self.ledger.positions,
            "closed_round_trip_count": self.ledger.closed_count,
            "winning_round_trip_count": self.ledger.winning_count,
            "trades": self.trades if self.details else None,
            "fills": self.fills if self.details else None,
            "execution_summary": self.stats.summary(blocked_final=blocked_final),
        }


def _simulate_trades_from_masks(
    closes: np.ndarray,
    volumes: np.ndarray,
    entry_mask: np.ndarray,
    exit_mask: np.ndarray,
    initial_capital: float,
    commission_rate: float,
    slippage_calc: Optional[SlippageCalculator] = None,
    tradability_mask: Optional[np.ndarray] = None,
    return_trades: bool = False,
    klines: Optional[List[Dict[str, Any]]] = None,
    params: Optional[Dict[str, Any]] = None,
    signal_events: Optional[List[StrategySignalEvent]] = None,
) -> Dict[str, Any]:
    """按 entry/exit 掩码执行交易仿真，支持逐笔滑点与可交易过滤。"""
    replay = _DailyReplay(
        closes,
        volumes,
        initial_capital,
        commission_rate,
        slippage_calc,
        tradability_mask,
        return_trades,
        klines,
        params,
        signal_events,
    )
    return replay.run(entry_mask, exit_mask)

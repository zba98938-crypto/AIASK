"""Round-trip accounting for a single open long position, including partial exits."""

from __future__ import annotations

from typing import Any

import numpy as np

from .execution import trade_time


class RoundTripLedger:
    def __init__(self, klines: list[dict[str, Any]] | None):
        self.klines = klines
        self.positions: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.closed_count = 0
        self.winning_count = 0

    def start(self, index: int, quantity: int, entry_price: float) -> None:
        self.current = {
            "round_trip_id": f"round_trip_{len(self.positions) + 1}",
            "status": "open",
            "entry_index": int(index),
            "entry_time": trade_time(self.klines, index),
            "entry_qty": int(quantity),
            "entry_notional": float(quantity * entry_price),
            "remaining_qty": int(quantity),
            "exited_qty": 0,
            "exit_notional": 0.0,
            "avg_entry_price": float(entry_price),
            "avg_exit_price": None,
            "realized_pnl": 0.0,
            "realized_return": None,
            "hold_days": None,
            "exit_index": None,
            "exit_time": None,
            "exit_reason": None,
            "partial_exit_count": 0,
            "exit_actions": [],
        }

    def average_cost(self) -> float:
        if self.current is None:
            return 0.0
        # Preserve the original notional division, including its rounding.
        return self.current["entry_notional"] / max(self.current["entry_qty"], 1)

    def record_exit(
        self,
        index: int,
        quantity: int,
        exit_price: float,
        realized_pnl: float,
        *,
        action: str,
        reason: str | None,
    ) -> None:
        position = self.current
        if position is None or quantity <= 0:
            return
        position["exited_qty"] += int(quantity)
        position["remaining_qty"] = max(0, position["remaining_qty"] - int(quantity))
        position["exit_notional"] += float(quantity * exit_price)
        position["realized_pnl"] += float(realized_pnl)
        position["exit_actions"].append(
            {
                "index": int(index),
                "time": trade_time(self.klines, index),
                "action": action,
                "reason": reason,
                "qty": int(quantity),
                "price": float(exit_price),
                "realized_pnl": float(realized_pnl),
            }
        )
        position["exit_reason"] = str(reason or action or position["exit_reason"] or "").strip() or None
        if position["remaining_qty"] > 0:
            position["partial_exit_count"] += 1
            return
        self.finish(index, status="closed")
        self.closed_count += 1
        if position["realized_pnl"] > 0:
            self.winning_count += 1

    def finish(self, index: int, *, status: str, reason: str | None = None) -> None:
        position = self.current
        if position is None:
            return
        notional = position["entry_notional"]
        exited = position["exited_qty"]
        position.update(
            status=status,
            avg_exit_price=position["exit_notional"] / exited if exited > 0 else None,
            realized_return=position["realized_pnl"] / notional if notional > 0 else 0.0,
            hold_days=max(1, int(index - int(position["entry_index"] or index))),
            exit_index=int(index) if exited > 0 else None,
            exit_time=trade_time(self.klines, index) if exited > 0 else None,
        )
        if status != "closed":
            position["exit_reason"] = str(reason or position["exit_reason"] or status).strip() or status
        self.positions.append(position)
        self.current = None

    def metrics(self) -> tuple[float | None, float | None]:
        # Without a closed trade neither rate nor holding period is measurable.
        if not self.closed_count:
            return None, None
        holding_days = [float(item["hold_days"] or 0.0) for item in self.positions if item["status"] == "closed"]
        return float(self.winning_count / self.closed_count), float(np.mean(holding_days))

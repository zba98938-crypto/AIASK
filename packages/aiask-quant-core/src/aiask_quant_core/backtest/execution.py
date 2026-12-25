"""Order-size constraints, executable prices and aggregate fill statistics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np

from .costs import _estimate_capacity_penalty_bps, arrival_cost
from .validation import _safe_float


def trade_time(klines: list[dict[str, Any]] | None, index: int) -> str:
    if klines is None or index < 0 or index >= len(klines):
        return ""
    row = klines[index]
    return str(row.get("date", row.get("trade_date", row.get("time", ""))))


def _resolve_execution_price(
    index: int,
    *,
    closes: np.ndarray,
    klines: Optional[List[Dict[str, Any]]],
    policy: str,
) -> Optional[float]:
    """Strict open mode never falls back to the close."""
    if str(policy or "").strip().lower() == "next_open":
        if klines is None or index < 0 or index >= len(klines):
            return None
        value = _safe_float(klines[index].get("open"), 0.0)
        return float(value) if value > 0 and np.isfinite(value) else None
    if index < 0 or index >= len(closes):
        return None
    value = float(closes[index])
    return value if value > 0 and np.isfinite(value) else None


def _round_down_lot(shares: int, lot_size: int) -> int:
    normalized_shares = max(0, int(shares or 0))
    normalized_lot = max(1, int(lot_size or 1))
    if normalized_lot <= 1:
        return normalized_shares
    return (normalized_shares // normalized_lot) * normalized_lot


def reduction_quantity(shares: int, units: float, lot_size: int) -> int:
    requested = _round_down_lot(max(1, int(round(float(shares) * float(units)))), lot_size)
    return requested if requested > 0 else shares


def _rolling_average_volume(volumes: np.ndarray, index: int, window: int = 20) -> float:
    if index < 0:
        return 0.0
    start = max(0, int(index) - max(1, int(window or 20)) + 1)
    window_volumes = np.asarray(volumes[start : int(index) + 1], dtype=float)
    positive = window_volumes[np.isfinite(window_volumes) & (window_volumes > 0)]
    if positive.size == 0:
        return 0.0
    return float(np.mean(positive))


def _rejected_fill(
    requested: int,
    reason: str,
    rolling_adv: float,
    day_volume: float | None = None,
    *,
    capacity_limited: bool = False,
) -> dict[str, Any]:
    rejection = {
        "requested_shares": requested,
        "filled_shares": 0,
        "rejected_shares": requested,
        "partial_fill": False,
        "blocked_reason": reason,
    }
    if day_volume is not None:
        rejection["day_volume"] = day_volume
        rejection["rolling_adv_20"] = rolling_adv
    rejection.update(actual_participation_rate=0.0, adv_utilization=None)
    if day_volume is None:
        rejection["rolling_adv_20"] = rolling_adv
    rejection.update(capacity_limited=capacity_limited, execution_penalty_bps=0.0)
    return rejection


def _resolve_order_fill(
    requested_shares: int,
    *,
    index: int,
    volumes: np.ndarray,
    tradability_mask: Optional[np.ndarray],
    lot_size: int,
    args: Dict[str, Any],
) -> Dict[str, Any]:
    requested = max(0, int(requested_shares or 0))
    normalized_lot = max(1, int(lot_size or 1))
    if requested <= 0:
        return _rejected_fill(0, "no_requested_shares", _rolling_average_volume(volumes, index))

    day_volume = float(volumes[index]) if 0 <= index < len(volumes) else 0.0
    rolling_adv_20 = _rolling_average_volume(volumes, index)
    if tradability_mask is not None and not bool(tradability_mask[index]):
        return _rejected_fill(requested, "not_tradable", rolling_adv_20, day_volume)
    if day_volume <= 0:
        return _rejected_fill(requested, "zero_volume", rolling_adv_20, day_volume)

    capacity_caps: list[int] = []
    capacity_participation_rate = _safe_float(args.get("capacity_participation_rate"), 0.0)
    adv_ratio_limit = _safe_float(args.get("adv_ratio_limit"), 0.0)
    if capacity_participation_rate > 0:
        capacity_caps.append(max(0, int(np.floor(day_volume * capacity_participation_rate))))
    if adv_ratio_limit > 0 and rolling_adv_20 > 0:
        capacity_caps.append(max(0, int(np.floor(rolling_adv_20 * adv_ratio_limit))))
    max_fillable = min(requested, min(capacity_caps)) if capacity_caps else requested
    filled = _round_down_lot(max_fillable, normalized_lot)
    if filled <= 0:
        reason = "capacity_below_lot" if capacity_caps else "below_min_trade_lot"
        return _rejected_fill(requested, reason, rolling_adv_20, day_volume, capacity_limited=bool(capacity_caps))

    rejected = max(0, requested - filled)
    actual_participation_rate = (filled / day_volume) if day_volume > 0 else 0.0
    actual_adv_ratio = (filled / rolling_adv_20) if rolling_adv_20 > 0 else 0.0
    adv_utilization = (actual_adv_ratio / adv_ratio_limit) if adv_ratio_limit > 0 else None
    _, arrival_bps = arrival_cost(args)
    market_impact_bps = _safe_float(args.get("market_impact_bps"), 0.0)
    capacity_penalty_bps = _estimate_capacity_penalty_bps(
        args,
        actual_participation_rate=actual_participation_rate,
        adv_utilization=adv_utilization,
    )

    return {
        "requested_shares": requested,
        "filled_shares": filled,
        "rejected_shares": rejected,
        "partial_fill": rejected > 0,
        "blocked_reason": "capacity_limited" if rejected > 0 else None,
        "day_volume": day_volume,
        "rolling_adv_20": rolling_adv_20,
        "actual_participation_rate": round(actual_participation_rate, 6),
        "actual_adv_ratio": round(actual_adv_ratio, 6) if actual_adv_ratio > 0 else 0.0,
        "adv_utilization": round(adv_utilization, 4) if adv_utilization is not None else None,
        "capacity_limited": bool(capacity_caps and rejected > 0),
        "execution_penalty_bps": round(arrival_bps + max(0.0, market_impact_bps) + capacity_penalty_bps, 4),
        "capacity_penalty_bps": round(capacity_penalty_bps, 4),
    }


def fill_quantities(fill: dict[str, Any], shares: int) -> dict[str, Any]:
    """Use settled quantity alongside the order's original liquidity report."""
    requested = int(fill.get("requested_shares") or shares)
    return {
        "requested_shares": requested,
        "filled_shares": int(shares),
        "rejected_shares": int(fill.get("rejected_shares") or 0),
        "fill_ratio": round(int(shares) / max(requested, 1), 6) if requested > 0 else 0.0,
        "blocked_reason": fill.get("blocked_reason"),
        "partial_fill": bool(fill.get("partial_fill")),
    }


@dataclass
class ExecutionStats:
    """Count attempts independently of whether detailed fills were requested."""

    attempts: int = 0
    failed: int = 0
    partial: int = 0
    requested: int = 0
    filled: int = 0
    rejected: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    participation: list[float] = field(default_factory=list)
    utilization: list[float] = field(default_factory=list)
    notional: float = 0.0
    penalty_notional: float = 0.0

    def record(self, fill: dict[str, Any], *, fallback: str = "fill_blocked") -> str | None:
        filled = int(fill.get("filled_shares") or 0)
        self.attempts += 1
        self.requested += int(fill.get("requested_shares") or 0)
        self.filled += filled
        self.rejected += int(fill.get("rejected_shares") or 0)
        if fill.get("actual_participation_rate"):
            self.participation.append(float(fill["actual_participation_rate"]))
        if fill.get("adv_utilization") is not None:
            self.utilization.append(float(fill["adv_utilization"]))

        if filled <= 0:
            self.failed += 1
            reason = str(fill.get("blocked_reason") or fallback)
        elif fill.get("partial_fill"):
            self.partial += 1
            reason = str(fill.get("blocked_reason") or "capacity_limited")
        else:
            return None
        self.reasons[reason] = self.reasons.get(reason, 0) + 1
        return reason

    def settle(self, fill: dict[str, Any], notional: float) -> None:
        self.notional += float(notional)
        self.penalty_notional += float(fill.get("execution_penalty_bps") or 0.0) * float(notional)

    def summary(self, *, blocked_final: bool = False) -> dict[str, Any]:
        # A failed forced liquidation historically returns just the attempted volume counters.
        result = {"order_attempt_count": self.attempts}
        if not blocked_final:
            result["filled_order_count"] = max(0, self.attempts - self.failed)
        result.update(
            failed_order_count=self.failed,
            partial_fill_count=self.partial,
            requested_shares=self.requested,
            filled_shares=self.filled,
            rejected_shares=self.rejected,
            fill_rate=round(self.filled / self.requested, 6) if self.requested > 0 else 0.0,
            failed_fill_rate=round(self.failed / self.attempts, 6) if self.attempts > 0 else 0.0,
            blocked_reason_counts=dict(self.reasons),
        )
        if not blocked_final:
            result.update(
                avg_participation_rate=round(float(np.mean(self.participation)), 6) if self.participation else 0.0,
                max_participation_rate=round(float(np.max(self.participation)), 6) if self.participation else 0.0,
                avg_adv_utilization=round(float(np.mean(self.utilization)), 6) if self.utilization else None,
                max_adv_utilization=round(float(np.max(self.utilization)), 6) if self.utilization else None,
                avg_execution_penalty_bps=round(self.penalty_notional / self.notional, 4) if self.notional > 0 else 0.0,
            )
        return result

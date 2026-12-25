"""Order decisions independent of persistence and the service controller."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

from .support import _parse_datetime, _safe_float, _safe_int


def snapshot_playbook(playbook: dict) -> dict:
    """Validate and copy the five sections before the guard or any signal I/O."""
    return {
        section: dict(playbook.get(section) or {})
        for section in ("entry_policy", "exit_policy", "adverse_move_policy", "reentry_policy", "position_policy")
    }


def order_price(base_price: float, direction: str, order_style: str, max_slippage_bps: float) -> float:
    if order_style != "marketable_limit" or max_slippage_bps <= 0:
        return round(float(base_price), 4)
    multiplier = 1.0 + (max_slippage_bps / 10000.0)
    if direction == 'sell':
        multiplier = max(0.0, 1.0 - (max_slippage_bps / 10000.0))
    return round(float(base_price) * multiplier, 4)


@dataclass(frozen=True)
class OrderPolicy:
    base_budget_pct: float
    max_position_pct: float
    max_concurrent_positions: int
    order_style: str
    max_slippage_bps: float
    cooldown_days: int
    initial_stop_loss_pct: float
    time_stop_days: int
    loss_bands: list[dict]

    @classmethod
    def from_playbook(cls, runtime_playbook: dict) -> OrderPolicy:
        entry_policy = runtime_playbook.get("entry_policy") or {}
        exit_policy = runtime_playbook.get("exit_policy") or {}
        adverse_move_policy = runtime_playbook.get("adverse_move_policy") or {}
        reentry_policy = runtime_playbook.get("reentry_policy") or {}
        position_policy = runtime_playbook.get("position_policy") or {}
        base_budget_pct = max(0.01, _safe_float(position_policy.get("base_budget_pct"), 0.12))
        max_position_pct = max(0.02, _safe_float(position_policy.get("max_position_pct"), 0.25))
        max_concurrent_positions = max(1, _safe_int(position_policy.get("max_concurrent_positions"), 2))
        order_style = str(entry_policy.get("order_style") or "limit").strip().lower() or "limit"
        max_slippage_bps = max(0.0, _safe_float(entry_policy.get("max_slippage_bps"), 0.0))
        cooldown_days = max(0, _safe_int(reentry_policy.get("cooldown_days"), 0))
        initial_stop_loss_pct = max(0.0, _safe_float(exit_policy.get("initial_stop_loss_pct"), 0.0))
        time_stop_days = max(0, _safe_int(exit_policy.get("time_stop_days"), 0))
        loss_bands = sorted(
            [
                dict(item or {})
                for item in list(adverse_move_policy.get("loss_bands") or [])
                if _safe_float((item or {}).get("threshold_pct") or (item or {}).get("loss_pct"), 0.0) > 0
            ],
            key=lambda item: _safe_float(item.get("threshold_pct") or item.get("loss_pct"), 0.0),
        )
        return cls(
            base_budget_pct, max_position_pct, max_concurrent_positions,
            order_style, max_slippage_bps, cooldown_days, initial_stop_loss_pct, time_stop_days, loss_bands,
        )

    def price(self, base_price: float, direction: str) -> float:
        return order_price(base_price, direction, self.order_style, self.max_slippage_bps)

    def cooldown_active(self, latest_closed: dict, signal_date: date) -> bool:
        if self.cooldown_days <= 0:
            return False
        closed_at = _parse_datetime(latest_closed.get("closed_at") or latest_closed.get("exit_ts"))
        if closed_at is None:
            return False
        reference = datetime.combine(signal_date, datetime.min.time(), tzinfo=timezone.utc)
        return (reference - closed_at).days < self.cooldown_days

    def buy_size(self, current_capital: float, total_value: float, price: float) -> tuple[int, float]:
        """Return whole-lot quantity and the budget ceiling used by the scale decision."""
        budget_per_trade = max(
            min(current_capital * self.base_budget_pct, total_value * self.max_position_pct),
            5000.0,
        )
        min_lot_cost = float(price) * 100.0
        max_affordable_budget = max(
            0.0,
            min(float(current_capital), float(total_value) * self.max_position_pct),
        )
        if budget_per_trade < min_lot_cost <= max_affordable_budget:
            budget_per_trade = min_lot_cost
        shares = int(budget_per_trade / price / 100) * 100
        return shares, max_affordable_budget

    def exit_decision(
        self, position: dict, open_position: dict, latest_price: float, signal_date: date
    ) -> tuple[str, int] | None:
        """Apply hard stops before the first applicable loss band, reducing a position at most once."""
        shares = int(position.get("quantity") or 0)
        entry_price = _safe_float(position.get('cost_price'), 0.0)
        pnl_ratio = (latest_price / entry_price - 1.0) if entry_price > 0 else 0.0
        prior_exit_shares = int(open_position.get("exit_shares") or 0)
        reason = None
        exit_shares = shares
        if self.initial_stop_loss_pct > 0 and pnl_ratio <= -self.initial_stop_loss_pct:
            reason = 'runtime_playbook_stop_loss'
        elif self.time_stop_days > 0:
            opened_at = _parse_datetime(open_position.get('opened_at') or open_position.get('entry_ts'))
            reference = datetime.combine(signal_date, datetime.min.time(), tzinfo=timezone.utc)
            if opened_at is not None and (reference - opened_at).days >= self.time_stop_days:
                reason = 'runtime_playbook_time_stop'
        if reason is None:
            for band in self.loss_bands:
                threshold = abs(_safe_float(band.get("threshold_pct") or band.get("loss_pct"), 0.0))
                action = str(band.get("action") or "").strip().lower()
                if threshold <= 0 or action in {"", "hold"} or pnl_ratio > -threshold:
                    continue
                if action == 'reduce':
                    if prior_exit_shares > 0:
                        continue
                    reduced = int((shares * 0.5) / 100) * 100
                    exit_shares = reduced if reduced >= 100 else shares
                else:
                    exit_shares = shares
                reason = f"runtime_playbook_{str(band.get('label') or action).strip().lower()}"
                break
        return (reason, exit_shares) if reason else None

"""One order batch per account and signal day. Process risk exits before strategy entries."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from typing import Callable

from .policy import OrderPolicy
from .store import account_has_history, orders_for_day, persist_order, trade_positions_for_account
from .support import (
    DEFAULT_INCUBATION_CAPITAL, _build_signal_id, _get_async_db_method,
    _safe_float, _save_trade_position_seed,
)


@dataclass(frozen=True)
class OrderHooks:
    """Resolve these at the service boundary so each host retains its own evidence adapters."""

    position_id: Callable
    persist_signal: Callable
    persist_runtime: Callable


class SignalOrderBatch:
    def __init__(self, service, db, strategy: dict, signal_date: date, account: dict, hooks: OrderHooks):
        self.service = service
        self.db = db
        self.strategy = strategy
        self.signal_date = signal_date
        self.account = account
        self.account_id = account["id"]
        self.hooks = hooks
        self.created: list[dict] = []
        self.skipped = 0
        self.skip_reason_counts: dict[str, int] = {}
        self.blocked_by_execution_guard = 0
        self.capital_scaled_for_min_lot = False
        self.capital_scale_events: list[dict] = []

    async def run(self, playbook: dict, execution_guard: dict, resolve_codes: Callable) -> dict:
        self.execution_guard = execution_guard
        signals = await self.db.get_signals(
            self.strategy["id"], start_date=self.signal_date, end_date=self.signal_date, limit=200,
        )
        allowed_codes = resolve_codes(self.strategy)
        if allowed_codes:
            signals = [
                item for item in list(signals or [])
                if str((item or {}).get('code') or '').strip() in allowed_codes
            ]
        await self._load_book(playbook)
        await self._risk_exits()
        await self._strategy_orders(signals)
        return await self._report()

    async def _load_book(self, playbook: dict) -> None:
        list_orders_method = _get_async_db_method(self.db, "list_strategy_paper_orders")
        existing_orders = await orders_for_day(self.db, self.strategy["id"], self.signal_date, list_orders_method)
        self.existing_keys = {(row.get("code"), row.get("direction")) for row in existing_orders}
        self.carried_pending_keys = await self.service._carried_pending_keys(
            self.db, strategy_id=self.strategy["id"], account_id=self.account_id, signal_date=self.signal_date,
        )
        self.existing_keys |= self.carried_pending_keys
        self.min_lot_capital_scale_enabled = str(
            os.getenv("INCUBATION_PAPER_MIN_LOT_CAPITAL_SCALE_ENABLED", "1")
        ).strip().lower() in {"1", "true", "yes", "on"}
        self.initial_capital = _safe_float(self.account.get('initial_capital'), DEFAULT_INCUBATION_CAPITAL)
        self.current_capital = _safe_float(
            self.account.get('current_capital') if self.account.get('current_capital') is not None else self.initial_capital,
            DEFAULT_INCUBATION_CAPITAL,
        )
        self.total_value = _safe_float(
            self.account.get('total_value') if self.account.get('total_value') is not None else self.current_capital,
            DEFAULT_INCUBATION_CAPITAL,
        )
        self.policy = OrderPolicy.from_playbook(playbook)
        self.positions = {
            str(item.get("stock_code") or "").strip(): dict(item)
            for item in await self.service._list_positions(self.db, self.account_id)
            if int(item.get("quantity") or 0) > 0
        }
        trade_positions = await trade_positions_for_account(self.db, self.strategy["id"], self.account_id)
        self.open_trade_positions: dict[str, dict] = {}
        self.latest_closed_by_code: dict[str, dict] = {}
        for row in list(trade_positions or []):
            item = dict(row or {})
            code = str(item.get("code") or "").strip()
            status = str(item.get("status") or "").strip().lower()
            if not code:
                continue
            if status in {"pending_entry", "open"}:
                self.open_trade_positions[code] = item
            elif status == "closed":
                self.latest_closed_by_code[code] = item
        self.account_has_paper_history = await account_has_history(
            self.db, self.strategy["id"], self.account_id, list_orders_method, self.positions, trade_positions,
        )
        self.active_position_codes = set(self.positions) | set(self.open_trade_positions)

    def _skip(self, reason: str) -> None:
        self.skipped += 1
        token = str(reason or "unknown").strip() or "unknown"
        self.skip_reason_counts[token] = self.skip_reason_counts.get(token, 0) + 1

    async def _maybe_scale_empty_account_for_min_lot(
        self, *,
        code: str,
        price: float,
        min_lot_cost: float,
        max_affordable_budget: float,
    ) -> bool:
        if min_lot_cost <= 0 or self.policy.max_position_pct <= 0:
            return False
        if min_lot_cost <= max_affordable_budget:
            return False
        if not self.min_lot_capital_scale_enabled:
            return False
        if self.account_has_paper_history or self.created:
            return False

        previous_capital = {
            "initial_capital": round(float(self.initial_capital), 4),
            "current_capital": round(float(self.current_capital), 4),
            "total_value": round(float(self.total_value), 4),
        }
        required_total_for_position_cap = float(min_lot_cost) / max(float(self.policy.max_position_pct), 1e-6)
        required_cash_for_order = float(min_lot_cost) * 1.002
        scaled_capital = round(
            max(
                DEFAULT_INCUBATION_CAPITAL,
                float(self.initial_capital),
                float(self.current_capital),
                float(self.total_value),
                required_total_for_position_cap,
                required_cash_for_order,
            ),
            4,
        )
        if scaled_capital <= max(float(self.initial_capital), float(self.current_capital), float(self.total_value)) + 0.01:
            return False

        updated_account = dict(self.account or {})
        updated_account["initial_capital"] = scaled_capital
        updated_account["current_capital"] = scaled_capital
        updated_account["total_value"] = scaled_capital
        self.account = await self.service._save_strategy_account(self.db, updated_account)
        self.initial_capital = _safe_float(self.account.get("initial_capital"), scaled_capital)
        self.current_capital = _safe_float(self.account.get("current_capital"), scaled_capital)
        self.total_value = _safe_float(self.account.get("total_value"), scaled_capital)
        self.capital_scaled_for_min_lot = True
        event_payload = {
            "account_id": self.account_id,
            "signal_date": str(self.signal_date),
            "code": code,
            "price": round(float(price), 4),
            "min_lot_cost": round(float(min_lot_cost), 4),
            "max_position_pct": round(float(self.policy.max_position_pct), 6),
            "previous_capital": previous_capital,
            "scaled_capital": {
                "initial_capital": round(float(self.initial_capital), 4),
                "current_capital": round(float(self.current_capital), 4),
                "total_value": round(float(self.total_value), 4),
            },
            "reason": "empty_paper_account_min_lot_affordability",
        }
        self.capital_scale_events.append(event_payload)
        await self.service._record_domain_event(
            self.db,
            self.strategy['id'],
            'incubation.paper_account_capital_scaled',
            event_payload,
            correlation_id=str(self.signal_date),
        )
        return True

    async def _maybe_seed_position(
        self, *,
        code: str,
        direction: str,
        signal_id: str,
        position_id: str,
        saved_order: dict,
    ) -> None:
        bound_position = self.open_trade_positions.get(code) if direction == 'sell' else {}
        await _save_trade_position_seed(
            self.db,
            {
                'position_id': position_id,
                'strategy_id': self.strategy['id'],
                'account_id': self.account_id,
                'signal_id': signal_id,
                'code': code,
                'direction': 'long',
                'status': 'pending_exit' if direction == 'sell' else 'pending_entry',
                'entry_order_id': str(saved_order.get('id')) if direction == 'buy' else (bound_position or {}).get('entry_order_id'),
                'exit_order_id': str(saved_order.get('id')) if direction == 'sell' else (bound_position or {}).get('exit_order_id'),
                'opened_at': (bound_position or {}).get('opened_at'),
                'last_trade_time': (bound_position or {}).get('last_trade_time'),
            },
        )

    async def _risk_exits(self) -> None:
        for code, position in list(self.positions.items()):
            if (code, 'sell') in self.existing_keys:
                continue
            shares = int(position.get('quantity') or 0)
            if shares <= 0:
                continue
            latest_price = await self.service._price_on_or_before(self.db, code, self.signal_date)
            if latest_price is None or latest_price <= 0:
                continue
            open_position = dict(self.open_trade_positions.get(code) or {})
            decision = self.policy.exit_decision(position, open_position, latest_price, self.signal_date)
            if decision is None:
                continue
            reason, exit_shares = decision
            signal_id = _build_signal_id(self.strategy['id'], {'reason': reason}, self.signal_date, code, 'sell')
            position_id = str((open_position or {}).get('position_id') or self.hooks.position_id(self.strategy['id'], self.account_id, code, signal_id))
            saved_order = await persist_order(
                self.db, self.strategy['id'], self.account_id, self.signal_date, self.policy.order_style,
                code=code,
                direction='sell',
                shares=exit_shares,
                price=self.policy.price(latest_price, 'sell'),
                source='runtime_playbook',
                signal_id=signal_id,
                position_id=position_id,
                reason=reason,
            )
            if saved_order is None:
                self._skip("order_persist_failed")
                continue
            self.created.append(saved_order)
            await self.hooks.persist_runtime(
                self.db,
                self.strategy,
                signal_id=signal_id,
                position_id=position_id,
                account_id=self.account_id,
                signal_date=self.signal_date,
                code=code,
                reason=reason,
            )
            await self._maybe_seed_position(
                code=code,
                direction='sell',
                signal_id=signal_id,
                position_id=position_id,
                saved_order=saved_order,
            )
            self.existing_keys.add((code, 'sell'))

    async def _strategy_orders(self, signals: list[dict]) -> None:
        for signal in signals:
            code = str(signal.get('code') or '').strip()
            latest_signal = int(signal.get('signal') or 0)
            if not code or latest_signal == 0:
                continue
            direction = 'buy' if latest_signal > 0 else 'sell'
            entry_is_observe_paper = False
            if direction == 'buy' and not self.execution_guard.get("allow_signal_entries"):
                # observe 诊断纸面交易:允许 observe 样本下零资本诊断单以积累前向证据,
                # 打破"无证据→不能formal、不能交易→无证据"死锁。结构损坏样本仍被 guard 拦。
                if self.execution_guard.get("allow_observe_paper_entries"):
                    entry_is_observe_paper = True
                else:
                    self.blocked_by_execution_guard += 1
                    self._skip("execution_guard_blocked")
                    continue
            if (code, direction) in self.carried_pending_keys:
                self._skip("order_already_pending")
                continue
            if (code, direction) in self.existing_keys:
                self._skip("duplicate_order")
                continue
            price = await self.service._price_on_or_before(self.db, code, self.signal_date)
            if price is None or price <= 0:
                self._skip("price_missing")
                continue
            if direction == 'buy':
                if code in self.active_position_codes:
                    self._skip("active_position_exists")
                    continue
                if self.policy.cooldown_active(self.latest_closed_by_code.get(code) or {}, self.signal_date):
                    self._skip("cooldown_active")
                    continue
                if len(self.active_position_codes) >= self.policy.max_concurrent_positions:
                    self._skip("max_concurrent_positions_reached")
                    continue
                shares, max_affordable_budget = self.policy.buy_size(self.current_capital, self.total_value, price)
                min_lot_cost = float(price) * 100.0
                if shares < 100 and min_lot_cost > max_affordable_budget:
                    scaled = await self._maybe_scale_empty_account_for_min_lot(
                        code=code,
                        price=price,
                        min_lot_cost=min_lot_cost,
                        max_affordable_budget=max_affordable_budget,
                    )
                    if scaled:
                        shares, max_affordable_budget = self.policy.buy_size(self.current_capital, self.total_value, price)
                if shares < 100:
                    reason = "min_lot_unaffordable" if min_lot_cost > max_affordable_budget else "shares_lt_100"
                    self._skip(reason)
                    continue
            else:
                position = dict(self.positions.get(code) or {})
                shares = int(position.get('quantity') or 0)
                # P0 FIX: fallback to open_trade_positions if no account-level position
                if shares <= 0:
                    trade_position = dict(self.open_trade_positions.get(code) or {})
                    shares = int(trade_position.get('quantity') or 0)
                if shares <= 0:
                    self._skip("sell_without_position")
                    continue
            signal_id = _build_signal_id(self.strategy['id'], dict(signal or {}), self.signal_date, code, direction)
            bound_position = self.open_trade_positions.get(code) if direction == 'sell' else None
            position_id = str((bound_position or {}).get('position_id') or '').strip()
            if not position_id:
                position_id = self.hooks.position_id(self.strategy['id'], self.account_id, code, signal_id)
            saved_order = await persist_order(
                self.db, self.strategy['id'], self.account_id, self.signal_date, self.policy.order_style,
                code=code,
                direction=direction,
                shares=shares,
                price=self.policy.price(price, direction),
                source='observe_paper_diagnostic' if entry_is_observe_paper else 'strategy_signal',
                signal_id=signal_id,
                position_id=position_id,
            )
            if saved_order is None:
                self._skip("order_persist_failed")
                continue
            self.created.append(saved_order)
            await self._maybe_seed_position(
                code=code,
                direction=direction,
                signal_id=signal_id,
                position_id=position_id,
                saved_order=saved_order,
            )
            await self.hooks.persist_signal(
                self.db,
                self.strategy,
                signal_id=signal_id,
                position_id=position_id,
                account_id=self.account_id,
                signal_date=self.signal_date,
                code=code,
            )
            self.existing_keys.add((code, direction))
            if direction == 'buy':
                self.active_position_codes.add(code)

    async def _report(self) -> dict:
        counts = {
            "account_id": self.account_id,
            "created_count": len(self.created),
            "skipped_count": self.skipped,
            "skip_reason_counts": dict(self.skip_reason_counts),
            "blocked_by_execution_guard": self.blocked_by_execution_guard,
            "execution_guard": self.execution_guard,
            "capital_scaled_for_min_lot": self.capital_scaled_for_min_lot,
            "capital_scale_events": list(self.capital_scale_events),
        }
        if self.created or self.skipped:
            await self.service._record_domain_event(
                self.db,
                self.strategy["id"],
                "incubation.orders_synced",
                {
                    **counts,
                    "signal_date": str(self.signal_date),
                    "codes": [item.get("code") for item in self.created if item.get("code")],
                },
                correlation_id=str(self.signal_date),
            )
        return {"strategy_id": self.strategy["id"], **counts, "orders": self.created}

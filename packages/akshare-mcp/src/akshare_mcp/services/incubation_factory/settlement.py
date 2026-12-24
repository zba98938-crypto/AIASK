"""Settle existing orders and service explicitly requested paper-execution backlogs."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

from strategy_factory.api.incubation import IncubationWriteCount

from .cohorts import decode_strategy_candidate
from .intake import _resolve_db_async_method

logger = logging.getLogger(__name__)


@dataclass
class PaperSettlementService:
    dry_run: bool = False

    async def settle(
        self,
        db: Any,
        strategy: dict[str, Any],
        *,
        signal_result: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Settle paper orders created by the natural incubation run."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "filled_count": 0, "rejected_count": 0}
        sid = str((strategy or {}).get("id") or "").strip()
        raw_signal_date = (signal_result or {}).get("signal_date")
        signal_date = None
        if raw_signal_date:
            try:
                signal_date = date.fromisoformat(str(raw_signal_date)[:10])
            except ValueError:
                logger.warning("settle: invalid signal_date %r for %s; using synced session", raw_signal_date, sid)
        if signal_date is None:
            from .session_date import session_date_or_today

            signal_date = await session_date_or_today(db)

        from ..incubation import get_strategy_incubation_service

        settlement = await get_strategy_incubation_service().settle_orders(
            db,
            strategy,
            signal_date,
        )
        if settlement is None:
            raise RuntimeError("settlement_result_missing")
        result = dict(settlement)
        result.setdefault("strategy_id", sid)
        result.setdefault("signal_date", str(signal_date))
        return result

    @staticmethod
    def _coerce_date(value: Any) -> Optional[date]:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except Exception:
            try:
                return date.fromisoformat(text[:10])
            except Exception as _swallowed:
                logger.warning("coerce_date failed: %s: %s", type(_swallowed).__name__, _swallowed)
                return None

    async def _select_signal_only_paper_candidates(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int]:
        acquire = getattr(db, "acquire", None)
        if callable(acquire) and "acquire" in dir(db):
            async with acquire() as conn:
                rows = await conn.fetch(
                    """
                    WITH signal_stats AS (
                        SELECT
                            strategy_id,
                            COUNT(*) AS total_signals,
                            MAX(signal_date) AS latest_signal_date
                        FROM strategy_signals
                        WHERE COALESCE(signal, 0) <> 0
                        GROUP BY strategy_id
                    ),
                    order_stats AS (
                        SELECT strategy_id, COUNT(*) AS total_orders
                        FROM paper_orders
                        GROUP BY strategy_id
                    ),
                    account_candidates AS (
                        SELECT
                            s.*,
                            a.account_id AS paper_account_id,
                            a.stage AS observation_stage,
                            ss.total_signals AS signal_count,
                            ss.latest_signal_date AS latest_signal_date,
                            COALESCE(os.total_orders, 0) AS total_orders,
                            ROW_NUMBER() OVER (
                                PARTITION BY s.id
                                ORDER BY
                                    CASE a.stage
                                        WHEN 'paper' THEN 0
                                        WHEN 'warmup' THEN 1
                                        WHEN 'observe' THEN 2
                                        WHEN 'candidate' THEN 3
                                        ELSE 9
                                    END,
                                    datetime(COALESCE(a.updated_at, a.bound_at)) DESC
                            ) AS rn
                        FROM strategies s
                        JOIN strategy_incubation_accounts a
                          ON a.strategy_id = s.id
                        JOIN signal_stats ss
                          ON ss.strategy_id = s.id
                        LEFT JOIN order_stats os
                          ON os.strategy_id = s.id
                        LEFT JOIN paper_accounts pa
                          ON pa.id = a.account_id
                        WHERE a.status = 'active'
                          AND a.stage IN ('warmup', 'paper', 'observe', 'candidate')
                          AND COALESCE(pa.status, 'active') = 'active'
                          AND COALESCE(pa.account_type, 'incubation') = 'incubation'
                          AND COALESCE(os.total_orders, 0) = 0
                    ),
                    deduped AS (
                        SELECT *
                        FROM account_candidates
                        WHERE rn = 1
                    )
                    SELECT *, COUNT(*) OVER () AS signal_only_backlog_count
                    FROM deduped
                    ORDER BY
                        date(latest_signal_date) DESC,
                        signal_count DESC,
                        datetime(COALESCE(updated_at, created_at)) DESC
                    LIMIT $1
                    """,
                    int(limit),
                )
            candidates: list[dict[str, Any]] = []
            backlog_count = 0
            for row in list(rows or []):
                payload = dict(row or {})
                backlog_count = max(backlog_count, int(payload.get("signal_only_backlog_count") or 0))
                strategy = decode_strategy_candidate(db, payload)
                strategy["_latest_signal_date"] = payload.get("latest_signal_date")
                strategy["_signal_count"] = int(payload.get("signal_count") or 0)
                strategy["_signal_only_backlog_count"] = backlog_count
                candidates.append(strategy)
            return candidates, backlog_count

        unique: list[dict[str, Any]] = []
        seen: set[str] = set()
        for strategy in list(strategies or []):
            sid = str((strategy or {}).get("id") or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            unique.append(dict(strategy or {}))

        candidates = []
        for strategy in unique:
            sid = str(strategy.get("id") or "").strip()
            get_signals = _resolve_db_async_method(db, "get_signals")
            list_orders = _resolve_db_async_method(db, "list_strategy_paper_orders")
            try:
                signals = list(await get_signals(sid, limit=1) or []) if get_signals is not None else []
                orders = list(await list_orders(sid, limit=1) or []) if list_orders is not None else []
            except Exception as _swallowed:
                logger.warning("select_signal_only_paper_candidates failed: %s: %s", type(_swallowed).__name__, _swallowed)
                continue
            if signals and not orders:
                latest_signal_date = (signals[0] or {}).get("signal_date")
                strategy["_latest_signal_date"] = latest_signal_date
                strategy["_signal_count"] = 1
                candidates.append(strategy)
        return candidates[:limit], len(candidates)

    async def process_backlog(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Convert active signal-only incubation backlog into auditable paper execution."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                paper_execution_backlog_batch_limit,
                paper_execution_backlog_enabled,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}
        if not paper_execution_backlog_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}
        try:
            from ..incubation import get_strategy_incubation_service
            incubation_service = get_strategy_incubation_service()
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "skipped",
                "reason": "incubation_service_unavailable",
                "error": f"{type(exc).__name__}:{exc}",
                "evaluated": 0,
            }

        limit = paper_execution_backlog_batch_limit()
        try:
            selected, backlog_count = await self._select_signal_only_paper_candidates(
                db,
                strategies=strategies,
                limit=limit,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error",
                "reason": "candidate_selection_failed",
                "error": f"{type(exc).__name__}:{exc}",
                "evaluated": 0,
                "limit": limit,
            }

        if not selected:
            return {
                "status": "skipped",
                "reason": "no_signal_only_backlog",
                "candidate_count": int(backlog_count or 0),
                "signal_only_backlog_count": int(backlog_count or 0),
                "selected_count": 0,
                "evaluated": 0,
                "limit": limit,
            }

        grouped: dict[date, list[dict[str, Any]]] = {}
        missing_signal_date_count = 0
        for strategy in selected:
            signal_date = self._coerce_date(strategy.get("_latest_signal_date"))
            if signal_date is None:
                missing_signal_date_count += 1
                continue
            grouped.setdefault(signal_date, []).append(strategy)

        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        totals = {key: IncubationWriteCount() for key in (
            "orders_created", "orders_filled", "rejected_orders", "metrics_recorded",
        )}
        skip_reason_counts: dict[str, int] = {}

        for signal_date, batch in sorted(grouped.items(), key=lambda item: item[0], reverse=True):
            try:
                result = await incubation_service.process_strategies(
                    db,
                    batch,
                    signal_date=signal_date,
                )
                if result is None:
                    raise RuntimeError("paper_backlog_result_missing")
            except Exception as exc:
                for counter in totals.values():
                    counter.unknown("paper_backlog_partial_writes_unknown")
                errors.append({
                    "signal_date": str(signal_date),
                    "strategy_count": len(batch),
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                continue
            for key, counter in totals.items():
                counter.add(result, key, "paper_backlog")
            if result.get("status") in {"partial", "error", "failed"} or result.get("success") is False:
                errors.append({"signal_date": str(signal_date), "error": result.get("error") or result.get("status")})
            for reason, count in dict((result or {}).get("skip_reason_counts") or {}).items():
                token = str(reason or "unknown").strip() or "unknown"
                skip_reason_counts[token] = int(skip_reason_counts.get(token) or 0) + int(count or 0)
            for item in list((result or {}).get("items") or []):
                payload = dict(item or {})
                if payload.get("error"):
                    # process_strategies only sums the completed items. An item
                    # that failed after an intermediate write remains unknown.
                    for counter in totals.values():
                        counter.unknown("paper_backlog_partial_writes_unknown")
                    errors.append({
                        "strategy_id": payload.get("strategy_id"),
                        "signal_date": str(signal_date),
                        "error": str(payload.get("error")),
                    })
                payload.setdefault("signal_date", str(signal_date))
                items.append(payload)

        result_status = "ok" if not errors else "partial"
        if totals["orders_created"].value == 0 and selected:
            result_status = "pending_execution" if result_status == "ok" else result_status
        if not items and errors:
            result_status = "error"
        return {
            "status": result_status,
            "candidate_count": int(backlog_count or len(selected)),
            "signal_only_backlog_count": int(backlog_count or len(selected)),
            "selected_count": len(selected),
            "evaluated": len(items),
            "errors": len(errors),
            "limit": limit,
            "missing_signal_date_count": missing_signal_date_count,
            **totals["orders_created"].fields("orders_created"),
            **totals["orders_filled"].fields("orders_filled"),
            **totals["rejected_orders"].fields("rejected_orders"),
            **totals["metrics_recorded"].fields("metrics_recorded"),
            "skip_reason_counts": dict(skip_reason_counts),
            "items": items[:50],
            "error_items": errors[:20],
        }

    async def _select_exit_signal_candidates(
        self,
        db: Any,
        *,
        as_of: date,
        strategies: Optional[list[dict[str, Any]]] = None,
        limit: int = 200,
    ) -> tuple[list[dict[str, Any]], int]:
        """Select strategies with exit signal + open positions but no exit orders."""
        candidates: list[dict[str, Any]] = []

        unique: list[dict[str, Any]] = []
        seen: set[str] = set()
        for strategy in list(strategies or []):
            sid = str((strategy or {}).get("id") or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            unique.append(dict(strategy or {}))

        for strategy in unique:
            sid = str(strategy.get("id") or "").strip()
            if not sid:
                continue

            # Read a consistent snapshot through the adapter. A failed query
            # must reach process_exit_signals as candidate_selection_failed.
            async with db.acquire() as conn:
                rows = await conn.fetch(
                    """
                    WITH decisions AS (
                        SELECT p.position_id, p.strategy_id, p.account_id, p.code, p.opened_at,
                               s.signal, s.signal_date,
                               ROW_NUMBER() OVER (
                                   PARTITION BY p.position_id ORDER BY s.signal_date DESC, s.id DESC
                               ) AS recency
                        FROM strategy_trade_positions p
                        JOIN strategy_signals s ON s.strategy_id = p.strategy_id AND s.code = p.code
                        WHERE p.strategy_id = $1 AND p.status = 'open'
                          AND date(s.signal_date) BETWEEN date(substr(p.opened_at, 1, 10)) AND date($2)
                    )
                    SELECT d.position_id, d.code
                    FROM decisions d
                    WHERE d.recency = 1 AND d.signal = -1 AND NOT EXISTS (
                        SELECT 1 FROM paper_orders o
                        WHERE o.strategy_id = d.strategy_id AND o.account_id = d.account_id
                          AND o.code = d.code AND o.direction IN ('sell', 'exit', 'short')
                          AND (o.signal_date IS NULL OR date(o.signal_date) <= date($2))
                          AND (
                              o.status IN ('pending', 'submitted', 'partially_filled')
                              OR (
                                  o.status = 'filled' AND (
                                      o.position_id = d.position_id
                                      OR (o.position_id IS NULL AND date(o.signal_date) >= date(substr(d.opened_at, 1, 10)))
                                  )
                              )
                          )
                    )
                    ORDER BY d.position_id
                    """,
                    sid,
                    as_of,
                )
            if rows:
                strategy["_exit_signal_count"] = len({row["code"] for row in rows})
                strategy["_open_positions"] = [
                    {"id": row["position_id"], "code": row["code"]} for row in rows
                ]
                candidates.append(strategy)

        return candidates[:limit], len(candidates)

    async def process_exit_signals(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
        as_of: Optional[date] = None,
    ) -> dict[str, Any]:
        """Convert exit signals with open positions into exit orders."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}

        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                paper_execution_backlog_batch_limit,
                paper_execution_backlog_enabled,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}

        if not paper_execution_backlog_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}

        try:
            from ..incubation import get_strategy_incubation_service
            incubation_service = get_strategy_incubation_service()
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "skipped",
                "reason": "incubation_service_unavailable",
                "error": f"{type(exc).__name__}:{exc}",
                "evaluated": 0,
            }

        as_of_date = as_of or date.today()
        limit = paper_execution_backlog_batch_limit()

        try:
            selected, total_count = await self._select_exit_signal_candidates(
                db,
                as_of=as_of_date,
                strategies=strategies,
                limit=limit,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error",
                "reason": "candidate_selection_failed",
                "error": f"{type(exc).__name__}:{exc}",
                "evaluated": 0,
                "limit": limit,
            }

        if not selected:
            return {
                "status": "skipped",
                "reason": "no_exit_signal_backlog",
                "exit_signal_backlog_count": 0,
                "selected_count": 0,
                "evaluated": 0,
                "limit": limit,
            }

        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        exit_orders_created = IncubationWriteCount()
        exit_orders_filled = IncubationWriteCount()
        positions_closed = IncubationWriteCount()

        for strategy in selected:
            sid = str(strategy.get("id") or "").strip()
            open_positions = list(strategy.get("_open_positions") or [])
            exit_signal_count = int(strategy.get("_exit_signal_count") or 0)

            if not open_positions:
                continue

            codes = sorted({str(p.get("code") or "").strip() for p in open_positions if p.get("code")})
            if not codes:
                continue

            try:
                close_result = await incubation_service.force_close_open_positions(
                    db,
                    strategy,
                    as_of_date,
                    reason="exit_signal_driven_close",
                    source="incubation_factory_exit_signal",
                    codes=codes,
                    position_ids=[p["id"] for p in open_positions],
                )

                if close_result is None:
                    raise RuntimeError("exit_orders_result_missing")
                orders_created = close_result.get("orders_created", close_result.get("created_count"))
                orders_filled = close_result.get("orders_filled", 0)
                closed_count = close_result.get("positions_closed", 0)
                exit_orders_created.add(close_result, "orders_created", "exit_orders", fallback="created_count")
                exit_orders_filled.add(close_result, "orders_filled", "exit_orders")
                positions_closed.add(close_result, "positions_closed", "exit_orders")
                if close_result.get("status") in {"partial", "error", "failed"} or close_result.get("success") is False:
                    errors.append({"strategy_id": sid, "error": close_result.get("error") or close_result.get("status")})

                items.append({
                    "strategy_id": sid,
                    "exit_signal_count": exit_signal_count,
                    "open_position_count": len(open_positions),
                    "codes": codes,
                    "orders_created": orders_created,
                    "orders_filled": orders_filled,
                    "positions_closed": closed_count,
                })
            except Exception as exc:
                for counter in (exit_orders_created, exit_orders_filled, positions_closed):
                    counter.unknown("exit_orders_partial_writes_unknown")
                errors.append({
                    "strategy_id": sid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })

        result_status = "ok" if not errors else "partial"
        if exit_orders_created.value == 0 and selected:
            result_status = "pending_execution" if result_status == "ok" else result_status
        if not items and errors:
            result_status = "error"

        return {
            "status": result_status,
            "exit_signal_backlog_count": total_count,
            "selected_count": len(selected),
            "evaluated": len(items),
            "errors": len(errors),
            "limit": limit,
            **exit_orders_created.fields("exit_orders_created"),
            **exit_orders_filled.fields("exit_orders_filled"),
            **positions_closed.fields("positions_closed"),
            "items": items[:50],
            "error_items": errors[:20],
        }

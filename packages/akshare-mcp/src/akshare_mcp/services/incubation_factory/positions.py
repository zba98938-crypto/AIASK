"""Enforce declared holding periods and retire rejected paper positions."""
from __future__ import annotations

import logging
from dataclasses import dataclass
import json
from datetime import date, datetime
from typing import Any, Optional

from strategy_factory.api.incubation import IncubationWriteCount

from .intake import _resolve_db_async_method

logger = logging.getLogger(__name__)


async def _settle_close(
    service: Any, db: Any, strategy: dict[str, Any], as_of: date, created: int,
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    """Reconcile a close once and keep its acknowledgement separate from creation."""
    if created <= 0:
        return {"filled_count": 0, "rejected_count": 0}
    settle_orders = getattr(service, "settle_orders", None)
    if not callable(settle_orders):
        return {"filled_count": 0, "rejected_count": 0, "status": "skipped"}
    try:
        result = await settle_orders(db, strategy, as_of)
        if result is None:
            raise RuntimeError("settlement_result_missing")
        settlement = dict(result)
    except Exception as exc:
        settlement = {
            "status": "failed", "error": str(exc) or type(exc).__name__,
            "error_type": type(exc).__name__,
        }
    if settlement.get("status") in {"partial", "failed", "error"} or settlement.get("error") or settlement.get("success") is False:
        for name in ("filled_count", "rejected_count"):
            if settlement.get(name) is None:
                settlement[name] = None
                settlement.setdefault(name + "_reason", "settlement_partial_writes_unknown")
        errors.append({
            "strategy_id": strategy.get("id"), "phase": "settle_orders",
            "error_type": settlement.get("error_type", "settlement_failed"),
            "error": settlement.get("error") or settlement.get("reason") or settlement.get("status"),
        })
    return settlement


def _created_orders(result: dict[str, Any] | None) -> int:
    if not result or result.get("status") in {"failed", "error", "partial"} or result.get("success") is False:
        raise RuntimeError((result or {}).get("error") or "paper_close_result_unconfirmed")
    created = result.get("created_count", result.get("orders_created"))
    if created is None:
        raise RuntimeError("paper_close_order_count_unconfirmed")
    return int(created)


@dataclass
class PaperPositionService:
    dry_run: bool = False

    @staticmethod
    def _decode_mapping(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except Exception:
                return {}
            return dict(parsed) if isinstance(parsed, dict) else {}
        return {}

    @classmethod
    def max_holding_days(cls, strategy: dict[str, Any]) -> int:
        payload = dict(strategy or {})
        params = cls._decode_mapping(payload.get("params"))
        risk_rules = cls._decode_mapping(payload.get("risk_rules")) or cls._decode_mapping(
            params.get("risk_rules")
        )
        runtime_playbook = cls._decode_mapping(
            payload.get("runtime_playbook") or params.get("runtime_playbook")
        )
        exit_policy = cls._decode_mapping(runtime_playbook.get("exit_policy"))
        holding_window = cls._decode_mapping(
            payload.get("holding_window") or params.get("holding_window")
        )
        rule_contract = cls._decode_mapping(
            payload.get("rule_template_contract") or params.get("rule_template_contract")
        )
        default_risk = cls._decode_mapping(rule_contract.get("default_risk_constraints"))
        mapping_search = cls._decode_mapping(params.get("mapping_search"))
        candidates = (
            exit_policy.get("time_stop_days"),
            exit_policy.get("max_holding_days"),
            holding_window.get("max_days"),
            payload.get("hold_days"),
            params.get("hold_days"),
            mapping_search.get("hold"),
            risk_rules.get("max_holding_days"),
            default_risk.get("max_holding_days"),
        )
        for value in candidates:
            if value is None or str(value).strip() == "":
                continue
            try:
                days = int(float(value))
            except (TypeError, ValueError):
                continue
            if days > 0:
                return min(days, 365)
        return 0

    @staticmethod
    def _position_opened_date(position: dict[str, Any]) -> Optional[date]:
        for key in ("opened_at", "entry_ts", "last_trade_time", "created_at"):
            value = position.get(key)
            if not value:
                continue
            if isinstance(value, datetime):
                return value.date()
            if isinstance(value, date):
                return value
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
            except Exception as _swallowed:
                logger.warning("position_opened_date failed: %s: %s", type(_swallowed).__name__, _swallowed)
                continue
        return None

    async def close_stale(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
        as_of: Optional[date] = None,
    ) -> dict[str, Any]:
        """Emit paper exit orders for positions that exceed the strategy time stop."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                stale_paper_position_closure_batch_limit,
                stale_paper_position_closure_enabled,
                stale_paper_position_closure_grace_days,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}
        if not stale_paper_position_closure_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}

        list_positions = _resolve_db_async_method(db, "list_strategy_trade_positions")
        if list_positions is None:
            return {"status": "skipped", "reason": "db_method_missing", "evaluated": 0}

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

        unique: list[dict[str, Any]] = []
        seen: set[str] = set()
        for strategy in list(strategies or []):
            sid = str((strategy or {}).get("id") or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            unique.append(dict(strategy or {}))

        limit = stale_paper_position_closure_batch_limit()
        if not unique:
            return {
                "status": "skipped",
                "reason": "no_strategies",
                "candidate_count": 0,
                "selected_count": 0,
                "evaluated": 0,
                "limit": limit,
            }

        as_of_date = as_of or datetime.now().date()
        grace_days = stale_paper_position_closure_grace_days()
        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        skip_reasons: dict[str, int] = {}
        created_count = IncubationWriteCount()
        skipped_order_count = 0
        stale_position_count = 0
        orders_filled_count = IncubationWriteCount()
        rejected_order_count = IncubationWriteCount()
        metrics_recorded = IncubationWriteCount()
        orphaned_positions = 0
        acquire = getattr(db, "acquire", None)

        def _count(reason: str) -> None:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

        stale_profiles: list[dict[str, Any]] = []
        for strategy in unique:
            sid = str(strategy.get("id") or "").strip()
            max_holding_days = self.max_holding_days(strategy)
            if max_holding_days <= 0:
                _count("missing_time_stop")
                continue
            try:
                positions = await list_positions(strategy_id=sid, status="open", limit=200)
            except Exception as exc:  # noqa: BLE001
                errors.append({
                    "strategy_id": sid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                continue

            stale_codes: list[str] = []
            max_age_days = 0
            for row in list(positions or []):
                position = dict(row or {})
                code = str(position.get("code") or "").strip()
                opened_date = self._position_opened_date(position)
                if not code or opened_date is None:
                    continue
                age_days = max(0, (as_of_date - opened_date).days)
                max_age_days = max(max_age_days, age_days)
                if age_days >= max_holding_days + grace_days:
                    stale_codes.append(code)
            stale_codes = sorted(dict.fromkeys(stale_codes))
            if not stale_codes:
                _count("no_stale_open_positions")
                continue
            stale_profiles.append({
                "strategy": strategy,
                "strategy_id": sid,
                "max_holding_days": max_holding_days,
                "stale_codes": stale_codes,
                "max_age_days": max_age_days,
            })

        stale_profiles.sort(
            key=lambda item: (
                int(item.get("max_age_days") or 0),
                len(list(item.get("stale_codes") or [])),
                str(item.get("strategy_id") or ""),
            ),
            reverse=True,
        )
        close_selected = stale_profiles[:limit]
        if len(stale_profiles) > len(close_selected):
            skip_reasons["batch_limit_deferred"] = len(stale_profiles) - len(close_selected)

        for profile in close_selected:
            strategy = dict(profile.get("strategy") or {})
            sid = str(profile.get("strategy_id") or strategy.get("id") or "").strip()
            max_holding_days = int(profile.get("max_holding_days") or 0)
            stale_codes = list(profile.get("stale_codes") or [])
            max_age_days = int(profile.get("max_age_days") or 0)

            try:
                close_result = await incubation_service.force_close_open_positions(
                    db,
                    strategy,
                    as_of_date,
                    reason="stale_paper_position_time_stop",
                    source="incubation_factory_stale_close",
                    codes=stale_codes,
                )
                close_created = _created_orders(close_result)
            except Exception as exc:  # noqa: BLE001
                created_count.unknown("paper_close_partial_writes_unknown")
                errors.append({
                    "strategy_id": sid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                continue

            close_skipped = int((close_result or {}).get("skipped_count") or 0)
            created_count.confirmed += close_created
            skipped_order_count += close_skipped
            stale_position_count += len(stale_codes)
            settlement = await _settle_close(incubation_service, db, strategy, as_of_date, close_created, errors)
            orders_filled_count.add(settlement, "filled_count", "settlement")
            rejected_order_count.add(settlement, "rejected_count", "settlement")
            metric_recorded = False
            if close_created > 0:
                record_metrics = getattr(incubation_service, "record_metrics", None)
                if callable(record_metrics):
                    try:
                        metric = await record_metrics(db, strategy, as_of_date)
                    except Exception as exc:  # noqa: BLE001
                        metric_recorded = None
                        metrics_recorded.unknown("metrics_partial_writes_unknown")
                        errors.append({
                            "strategy_id": sid,
                            "phase": "record_metrics",
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        })
                    else:
                        metric_recorded = metric is not None
                        if metric_recorded:
                            metrics_recorded.confirmed += 1

            # A stale row can outlive its paper position (legacy backfills).
            # No sell order can be created for it; mark it orphaned so it does
            # not remain open forever.
            orphaned_for_strategy = 0
            # A pending or unacknowledged sell can still own the position.
            if callable(acquire) and not close_created and not close_skipped:
                try:
                    remaining = await list_positions(
                        strategy_id=sid, status="open", limit=200
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append({
                        "strategy_id": sid,
                        "phase": "remaining_positions",
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    })
                    remaining = []
                stale_set = set(stale_codes)
                for row in list(remaining or []):
                    item = dict(row or {})
                    position_id = str(item.get("position_id") or "").strip()
                    code = str(item.get("code") or "").strip()
                    if not position_id or code not in stale_set:
                        continue
                    async with acquire() as conn:
                        await conn.execute(
                            """
                            UPDATE strategy_trade_positions
                               SET status='orphaned_exit',
                                   closed_at=CURRENT_TIMESTAMP,
                                   exit_reason='stale_paper_position_cleanup_no_paper_position',
                                   updated_at=CURRENT_TIMESTAMP
                             WHERE position_id=$1 AND status='open'
                            """,
                            position_id,
                        )
                    orphaned_for_strategy += 1
                    orphaned_positions += 1

            items.append({
                "strategy_id": sid,
                "max_holding_days": max_holding_days,
                "grace_days": grace_days,
                "max_age_days": max_age_days,
                "stale_codes": stale_codes[:20],
                "created_count": close_created,
                "skipped_count": close_skipped,
                "filled_count": settlement.get("filled_count", 0),
                "rejected_count": settlement.get("rejected_count", 0),
                "orphaned_positions": orphaned_for_strategy,
                "metric_recorded": metric_recorded,
            })

        result_status = "ok" if not errors else "partial"
        if not items and errors:
            result_status = "error"
        result = {
            "status": result_status,
            "as_of": str(as_of_date),
            "candidate_count": len(unique),
            "selected_count": len(unique),
            "stale_candidate_count": len(stale_profiles),
            "closure_selected_count": len(close_selected),
            "evaluated": len(items),
            "errors": len(errors),
            "limit": limit,
            "grace_days": grace_days,
            "stale_position_count": stale_position_count,
            **created_count.fields("created_count"),
            "skipped_order_count": skipped_order_count,
            **orders_filled_count.fields("orders_filled"),
            **rejected_order_count.fields("rejected_orders"),
            **metrics_recorded.fields("metrics_recorded"),
            "orphaned_positions": orphaned_positions,
            **orders_filled_count.fields("closed_round_trip_candidates"),
            "skip_reasons": skip_reasons,
            "items": items[:50],
            "error_items": errors[:20],
        }
        logger.info(
            "IncubationFactory stale paper position closure: status=%s evaluated=%d "
            "stale_positions=%d created_orders=%s errors=%d",
            result_status,
            len(items),
            stale_position_count,
            created_count.value,
            len(errors),
        )
        return result

    async def close_rejected(
        self,
        db: Any,
        *,
        as_of: Optional[date] = None,
    ) -> dict[str, Any]:
        """Close paper positions held by strategies outside the execution universe.

        ``ExecutionUniverseContract`` excludes rejected/archived/deprecated
        strategies, so a position they still hold can never receive an exit
        signal.  This phase is lifecycle hygiene: the position must not outlive
        the strategy's admission status.
        """
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                rejected_strategy_position_cleanup_batch_limit,
                rejected_strategy_position_cleanup_enabled,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}
        if not rejected_strategy_position_cleanup_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}

        list_positions = _resolve_db_async_method(db, "list_strategy_trade_positions")
        if list_positions is None:
            return {"status": "skipped", "reason": "db_method_missing", "evaluated": 0}
        try:
            positions = await list_positions(status="open", limit=5000)
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error",
                "reason": "position_query_failed",
                "error": f"{type(exc).__name__}:{exc}",
                "evaluated": 0,
            }

        codes_by_strategy: dict[str, list[str]] = {}
        for row in list(positions or []):
            position = dict(row or {})
            sid = str(position.get("strategy_id") or "").strip()
            code = str(position.get("code") or "").strip()
            if not sid or not code:
                continue
            codes_by_strategy.setdefault(sid, []).append(code)
        if not codes_by_strategy:
            return {
                "status": "skipped",
                "reason": "no_open_positions",
                "candidate_strategy_count": 0,
                "evaluated": 0,
            }

        get_strategy = getattr(db, "get_strategy", None)
        if not callable(get_strategy):
            return {
                "status": "skipped",
                "reason": "get_strategy_missing",
                "candidate_strategy_count": len(codes_by_strategy),
                "evaluated": 0,
            }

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

        limit = rejected_strategy_position_cleanup_batch_limit()
        as_of_date = as_of or datetime.now().date()
        cleanup_statuses = {"rejected", "archived", "deprecated"}
        candidates: list[dict[str, Any]] = []
        for sid in sorted(codes_by_strategy):
            try:
                strategy = await get_strategy(sid)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "IncubationFactory rejected-position cleanup: strategy lookup failed for %s: %s",
                    sid,
                    exc,
                )
                continue
            if not strategy:
                continue
            if str((strategy or {}).get("status") or "").strip().lower() not in cleanup_statuses:
                continue
            candidates.append(dict(strategy or {}))

        selected = candidates[:limit]
        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        orders_created = IncubationWriteCount()
        orders_filled = IncubationWriteCount()
        orders_rejected = IncubationWriteCount()
        orphaned_positions = 0
        acquire = getattr(db, "acquire", None)
        for strategy in selected:
            sid = str(strategy.get("id") or "").strip()
            codes = sorted(dict.fromkeys(codes_by_strategy.get(sid) or []))
            if not codes:
                continue
            try:
                close_result = await incubation_service.force_close_open_positions(
                    db,
                    strategy,
                    as_of_date,
                    reason="strategy_rejected_cleanup",
                    source="incubation_factory_rejected_cleanup",
                    codes=codes,
                )
                created = _created_orders(close_result)
            except Exception as exc:  # noqa: BLE001
                orders_created.unknown("paper_close_partial_writes_unknown")
                errors.append({
                    "strategy_id": sid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                continue

            skipped = int(close_result.get("skipped_count") or 0)
            orders_created.confirmed += created
            settlement = await _settle_close(incubation_service, db, strategy, as_of_date, created, errors)
            orders_filled.add(settlement, "filled_count", "settlement")
            orders_rejected.add(settlement, "rejected_count", "settlement")

            # A strategy can carry duplicate open rows whose paper position was
            # already gone (legacy backfills).  They cannot receive a sell order,
            # so they must not stay in the open set after rejection.
            orphaned_for_strategy = 0
            if callable(acquire) and not created and not skipped:
                try:
                    remaining = await list_positions(
                        strategy_id=sid, status="open", limit=200
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append({
                        "strategy_id": sid,
                        "phase": "remaining_positions",
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    })
                    remaining = []
                code_set = set(codes)
                for row in list(remaining or []):
                    item = dict(row or {})
                    position_id = str(item.get("position_id") or "").strip()
                    code = str(item.get("code") or "").strip()
                    if not position_id or code not in code_set:
                        continue
                    async with acquire() as conn:
                        await conn.execute(
                            """
                            UPDATE strategy_trade_positions
                               SET status='orphaned_exit',
                                   closed_at=CURRENT_TIMESTAMP,
                                   exit_reason='strategy_rejected_cleanup_no_paper_position',
                                   updated_at=CURRENT_TIMESTAMP
                             WHERE position_id=$1 AND status='open'
                            """,
                            position_id,
                        )
                    orphaned_for_strategy += 1
                    orphaned_positions += 1

            items.append({
                "strategy_id": sid,
                "codes": codes[:20],
                "created_count": created,
                "skipped_count": skipped,
                "filled_count": settlement.get("filled_count", 0),
                "rejected_count": settlement.get("rejected_count", 0),
                "orphaned_positions": orphaned_for_strategy,
            })

        result_status = "ok" if not errors else "partial"
        if not items and errors:
            result_status = "error"
        result = {
            "status": result_status,
            "as_of": str(as_of_date),
            "open_position_strategy_count": len(codes_by_strategy),
            "candidate_strategy_count": len(candidates),
            "selected_count": len(selected),
            "evaluated": len(items),
            "limit": limit,
            **orders_created.fields("orders_created"),
            **orders_filled.fields("orders_filled"),
            **orders_rejected.fields("rejected_orders"),
            "orphaned_positions": orphaned_positions,
            "errors": len(errors),
            "items": items[:50],
            "error_items": errors[:20],
        }
        logger.info(
            "IncubationFactory rejected-strategy position cleanup: status=%s "
            "candidates=%d evaluated=%d created_orders=%s errors=%d",
            result_status,
            len(candidates),
            len(items),
            orders_created.value,
            len(errors),
        )
        return result

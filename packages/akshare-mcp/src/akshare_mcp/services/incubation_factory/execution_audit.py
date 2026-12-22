"""Select and evaluate execution evidence independently of scheduling and settlement."""
from __future__ import annotations

import logging
from dataclasses import dataclass
import inspect
from typing import Any, Optional

from strategy_factory.api.incubation import IncubationWriteCount

from .cohorts import decode_strategy_candidate
from .intake import _resolve_db_async_method

logger = logging.getLogger(__name__)


@dataclass
class ExecutionAuditService:
    dry_run: bool = False

    async def _select_native_evidence_backfill_candidates(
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
                    WITH trade_stats AS (
                        SELECT strategy_id, COUNT(*) AS trade_count
                        FROM paper_trades
                        GROUP BY strategy_id
                    ),
                    position_stats AS (
                        SELECT strategy_id, COUNT(*) AS position_count
                        FROM strategy_trade_positions
                        GROUP BY strategy_id
                    ),
                    evidence_stats AS (
                        SELECT strategy_id, COUNT(*) AS evidence_count
                        FROM strategy_signal_evidence
                        GROUP BY strategy_id
                    ),
                    account_candidates AS (
                        SELECT
                            s.*,
                            a.account_id AS paper_account_id,
                            a.stage AS observation_stage,
                            COALESCE(ts.trade_count, 0) AS trade_count,
                            COALESCE(ps.position_count, 0) AS position_count,
                            COALESCE(es.evidence_count, 0) AS evidence_count,
                            ROW_NUMBER() OVER (
                                PARTITION BY s.id
                                ORDER BY datetime(COALESCE(a.updated_at, a.bound_at)) DESC
                            ) AS rn
                        FROM strategies s
                        JOIN strategy_incubation_accounts a
                          ON a.strategy_id = s.id
                        LEFT JOIN paper_accounts pa
                          ON pa.id = a.account_id
                        LEFT JOIN trade_stats ts
                          ON ts.strategy_id = s.id
                        LEFT JOIN position_stats ps
                          ON ps.strategy_id = s.id
                        LEFT JOIN evidence_stats es
                          ON es.strategy_id = s.id
                        WHERE a.status = 'active'
                          AND a.stage IN ('warmup', 'paper', 'observe', 'candidate')
                          AND COALESCE(pa.status, 'active') = 'active'
                          AND COALESCE(pa.account_type, 'incubation') = 'incubation'
                          AND (COALESCE(ts.trade_count, 0) > 0 OR COALESCE(ps.position_count, 0) > 0)
                          AND COALESCE(es.evidence_count, 0) = 0
                    ),
                    deduped AS (
                        SELECT *
                        FROM account_candidates
                        WHERE rn = 1
                    )
                    SELECT *, COUNT(*) OVER () AS native_evidence_gap_count
                    FROM deduped
                    ORDER BY (trade_count + position_count) DESC,
                             datetime(COALESCE(updated_at, created_at)) DESC
                    LIMIT $1
                    """,
                    int(limit),
                )
            candidates: list[dict[str, Any]] = []
            gap_count = 0
            for row in list(rows or []):
                payload = dict(row or {})
                gap_count = max(gap_count, int(payload.get("native_evidence_gap_count") or 0))
                strategy = decode_strategy_candidate(db, payload)
                strategy["_paper_trade_count"] = int(payload.get("trade_count") or 0)
                strategy["_trade_position_count"] = int(payload.get("position_count") or 0)
                candidates.append(strategy)
            return candidates, gap_count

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
            list_trades = _resolve_db_async_method(db, "list_strategy_paper_trades")
            list_positions = _resolve_db_async_method(db, "list_strategy_trade_positions")
            list_evidence = _resolve_db_async_method(db, "list_strategy_signal_evidence")
            try:
                trades = list(await list_trades(sid, limit=1) or []) if list_trades is not None else []
                positions = (
                    list(await list_positions(strategy_id=sid, limit=1) or [])
                    if list_positions is not None
                    else []
                )
                evidence = (
                    list(await list_evidence(strategy_id=sid, limit=1) or [])
                    if list_evidence is not None
                    else []
                )
            except Exception as _swallowed:
                logger.warning("select_native_evidence_backfill_candidates failed: %s: %s", type(_swallowed).__name__, _swallowed)
                continue
            if (trades or positions) and not evidence:
                candidates.append(strategy)
        return candidates[:limit], len(candidates)

    async def backfill_native_evidence(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Backfill native signal evidence for strategies that already have paper execution."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                execution_audit_native_evidence_backfill_batch_limit,
                execution_audit_native_evidence_backfill_enabled,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}
        if not execution_audit_native_evidence_backfill_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}

        backfill = _resolve_db_async_method(db, "backfill_strategy_signal_evidence_native")
        if backfill is None:
            return {"status": "skipped", "reason": "db_method_missing", "evaluated": 0}

        limit = execution_audit_native_evidence_backfill_batch_limit()
        selected, gap_count = await self._select_native_evidence_backfill_candidates(
            db,
            strategies=strategies,
            limit=limit,
        )
        if not selected:
            return {
                "status": "skipped",
                "reason": "no_native_evidence_gaps",
                "trades_without_signal_evidence_count": int(gap_count or 0),
                "candidate_count": int(gap_count or 0),
                "selected_count": 0,
                "evaluated": 0,
                "limit": limit,
            }

        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        deltas = {
            key: IncubationWriteCount() for key in (
                "saved_signal_count", "saved_row_count", "proxy_backfilled_signal_count",
                "compile_stable_signal_count", "initial_existing_signal_count",
            )
        }
        for strategy in selected:
            sid = str((strategy or {}).get("id") or "").strip()
            if not sid:
                continue
            try:
                # Select the legacy positional convention before a write. A
                # TypeError raised *inside* the writer may follow a commit.
                try:
                    inspect.signature(backfill).bind(strategy_id=sid)
                except TypeError:
                    result = await backfill(sid)
                else:
                    result = await backfill(strategy_id=sid)
                if result is None:
                    raise RuntimeError("native_evidence_result_missing")
            except Exception as exc:
                for total in deltas.values():
                    total.unknown("native_evidence_partial_writes_unknown")
                errors.append({
                    "strategy_id": sid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                continue
            payload = dict(result)
            if payload.get("status") in {"failed", "error", "partial"} or payload.get("success") is False:
                errors.append({"strategy_id": sid, "error": payload.get("error") or payload.get("status")})
            details = {"strategy_id": sid, "status": payload.get("status")}
            for key, total in deltas.items():
                total.add(payload, key, "native_evidence")
                details[key] = payload.get(key)
            items.append(details)

        result_status = "ok" if not errors else "partial"
        if items and deltas["saved_signal_count"].value == 0 and deltas["initial_existing_signal_count"].value == 0:
            result_status = "needs_remediation" if result_status == "ok" else result_status
        if not items and errors:
            result_status = "error"
        return {
            "status": result_status,
            "trades_without_signal_evidence_count": int(gap_count or len(selected)),
            "candidate_count": int(gap_count or len(selected)),
            "selected_count": len(selected),
            "evaluated": len(items),
            "errors": len(errors),
            "limit": limit,
            **deltas["saved_signal_count"].fields("saved_signal_evidence_count"),
            **deltas["saved_row_count"].fields("saved_row_count"),
            **deltas["proxy_backfilled_signal_count"].fields("proxy_backfilled_signal_count"),
            **deltas["compile_stable_signal_count"].fields("compile_stable_signal_count"),
            **deltas["initial_existing_signal_count"].fields("initial_existing_signal_count"),
            "items": items[:50],
            "error_items": errors[:20],
        }

    async def evaluate(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Backfill execution lineage and persist acceptance snapshots for incubation work."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                execution_audit_acceptance_backfill_enabled,
                execution_audit_acceptance_batch_limit,
                execution_audit_acceptance_enabled,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}
        if not execution_audit_acceptance_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}

        run_acceptance = _resolve_db_async_method(db, "run_execution_audit_acceptance")
        if run_acceptance is None:
            return {"status": "skipped", "reason": "db_method_missing", "evaluated": 0}

        unique: list[dict[str, Any]] = []
        seen: set[str] = set()
        for strategy in list(strategies or []):
            sid = str((strategy or {}).get("id") or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            unique.append(dict(strategy or {}))

        def _safe_int(value: Any) -> int:
            try:
                return int(value or 0)
            except Exception as _swallowed:
                logger.warning("run_execution_audit_acceptance failed: %s: %s", type(_swallowed).__name__, _swallowed)
                return 0

        score_capable = any(
            hasattr(db, name)
            for name in (
                "list_strategy_trade_positions",
                "list_strategy_paper_trades",
                "list_strategy_paper_orders",
                "get_signals",
            )
        )

        async def _evidence_profile(strategy: dict[str, Any]) -> dict[str, Any]:
            sid = str((strategy or {}).get("id") or "").strip()
            if not sid:
                return {
                    "score": 0,
                    "has_audit_evidence": False,
                    "has_order_intent": False,
                    "has_signal": False,
                }
            score = 0
            has_audit_evidence = False
            has_order_intent = False
            has_signal = False
            if hasattr(db, "list_strategy_paper_trades"):
                try:
                    trades = await db.list_strategy_paper_trades(sid, limit=1)
                    if trades:
                        score += 100
                        has_audit_evidence = True
                except Exception as _swallowed:
                    logger.warning("run_execution_audit_acceptance failed: %s: %s", type(_swallowed).__name__, _swallowed)
                    pass
            if hasattr(db, "list_strategy_trade_positions"):
                try:
                    positions = await db.list_strategy_trade_positions(
                        strategy_id=sid,
                        limit=1,
                    )
                    if positions:
                        score += 75
                        has_audit_evidence = True
                except Exception as _swallowed:
                    logger.warning("run_execution_audit_acceptance failed: %s: %s", type(_swallowed).__name__, _swallowed)
                    pass
            if hasattr(db, "list_strategy_paper_orders"):
                try:
                    orders = await db.list_strategy_paper_orders(sid, limit=1)
                    if orders:
                        score += 25
                        has_order_intent = True
                except Exception as _swallowed:
                    logger.warning("run_execution_audit_acceptance failed: %s: %s", type(_swallowed).__name__, _swallowed)
                    pass
            if hasattr(db, "get_signals"):
                try:
                    signals = await db.get_signals(sid, limit=1)
                    if signals:
                        score += 5
                        has_signal = True
                except Exception as _swallowed:
                    logger.warning("run_execution_audit_acceptance failed: %s: %s", type(_swallowed).__name__, _swallowed)
                    pass
            return {
                "score": score,
                "has_audit_evidence": has_audit_evidence,
                "has_order_intent": has_order_intent,
                "has_signal": has_signal,
            }

        scored: list[tuple[int, int, dict[str, Any], dict[str, Any]]] = []
        awaiting_paper_execution_count = 0
        no_execution_evidence_count = 0
        for index, strategy in enumerate(unique):
            profile = await _evidence_profile(strategy)
            if score_capable and not bool(profile.get("has_audit_evidence")):
                no_execution_evidence_count += 1
                if bool(profile.get("has_order_intent")) or bool(profile.get("has_signal")):
                    awaiting_paper_execution_count += 1
            scored.append((_safe_int(profile.get("score")), -index, strategy, profile))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

        limit = execution_audit_acceptance_batch_limit()
        execution_scored = (
            [item for item in scored if bool(item[3].get("has_audit_evidence"))]
            if score_capable
            else scored
        )
        selected = [item[2] for item in execution_scored[:limit]]
        if not selected:
            pending_execution = bool(score_capable and awaiting_paper_execution_count > 0)
            return {
                "status": "pending_execution" if pending_execution else "skipped",
                "reason": "no_execution_evidence" if pending_execution else "no_strategies",
                "healthy": False if pending_execution else True,
                "evaluated": 0,
                "candidate_count": len(unique),
                "execution_evidence_candidate_count": len(execution_scored),
                "awaiting_paper_execution_count": awaiting_paper_execution_count,
                "no_execution_evidence_count": no_execution_evidence_count,
                "limit": limit,
            }

        backfill = bool(execution_audit_acceptance_backfill_enabled())
        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        status_counts: dict[str, int] = {}
        gate_status_counts: dict[str, int] = {}
        saved_signal_evidence_count = IncubationWriteCount()
        available_signal_evidence_count = 0
        proxy_backfilled_signal_count = IncubationWriteCount()
        compile_stable_signal_count = IncubationWriteCount()
        hard_gate_passed_count = 0
        overall_ready_count = 0
        native_lineage_ready_count = 0
        trade_evidence_ready_count = 0
        real_paper_round_trip_count = 0
        bootstrap_round_trip_count = 0
        closed_round_trip_count = 0
        open_position_count = 0
        estimated_round_trip_sample_debt = 0

        for strategy in selected:
            sid = str(strategy.get("id") or "").strip()
            try:
                acceptance = await run_acceptance(strategy_id=sid, backfill=backfill)
                if acceptance is None:
                    raise RuntimeError("execution_audit_result_missing")
            except Exception as exc:
                if backfill:
                    for counter in (saved_signal_evidence_count, proxy_backfilled_signal_count, compile_stable_signal_count):
                        counter.unknown("execution_audit_partial_writes_unknown")
                errors.append({
                    "strategy_id": sid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                continue

            matrix = dict((acceptance or {}).get("acceptance_matrix") or {})
            backfill_result = dict((acceptance or {}).get("backfill_result") or {})
            native_backfill = dict(backfill_result.get("native_signal_evidence") or {})
            verification = dict((acceptance or {}).get("verification") or {})
            coverage = dict(verification.get("coverage") or {})
            round_trip = dict(verification.get("trade_round_trip") or {})
            audit_summary = dict(
                (acceptance or {}).get("trade_audit_summary")
                or round_trip.get("audit_summary")
                or {}
            )
            status = str((acceptance or {}).get("status") or "unknown").strip() or "unknown"
            gate_status = (
                str((acceptance or {}).get("execution_audit_gate_status") or "").strip()
                or "missing"
            )
            status_counts[status] = status_counts.get(status, 0) + 1
            gate_status_counts[gate_status] = gate_status_counts.get(gate_status, 0) + 1

            signal_saved = _safe_int(native_backfill.get("saved_signal_count"))
            signal_available = max(
                _safe_int(coverage.get("strategy_signal_evidence_count")),
                signal_saved + _safe_int(native_backfill.get("initial_existing_signal_count")),
            )
            saved_signal_evidence_count.add(native_backfill, "saved_signal_count", "execution_audit")
            available_signal_evidence_count += signal_available
            proxy_backfilled_signal_count.add(native_backfill, "proxy_backfilled_signal_count", "execution_audit")
            compile_stable_signal_count.add(native_backfill, "compile_stable_signal_count", "execution_audit")
            if bool((acceptance or {}).get("execution_hard_gate_passed")):
                hard_gate_passed_count += 1
            if bool(matrix.get("overall_ready")):
                overall_ready_count += 1
            if bool(matrix.get("native_lineage_ready")):
                native_lineage_ready_count += 1
            if bool(matrix.get("trade_evidence_ready")):
                trade_evidence_ready_count += 1
            strategy_real_round_trips = _safe_int(
                audit_summary.get("real_paper_round_trip_count")
                or audit_summary.get("real_paper_round_trips")
                or audit_summary.get("realized_trade_count")
            )
            strategy_bootstrap_round_trips = _safe_int(
                audit_summary.get("bootstrap_round_trip_count")
                or audit_summary.get("bootstrap_round_trips")
            )
            strategy_closed_round_trips = _safe_int(
                audit_summary.get("closed_round_trip_count")
                or audit_summary.get("total_realized_trade_count")
                or strategy_real_round_trips + strategy_bootstrap_round_trips
            )
            strategy_open_positions = _safe_int(
                audit_summary.get("open_position_count")
                or dict(round_trip.get("position_status_counts") or {}).get("open")
            )
            required_trade_count = _safe_int(
                audit_summary.get("required_trade_count")
                or dict(audit_summary.get("hard_gate_metrics") or {}).get("required_trade_count")
                or 20
            )
            real_paper_round_trip_count += strategy_real_round_trips
            bootstrap_round_trip_count += strategy_bootstrap_round_trips
            closed_round_trip_count += strategy_closed_round_trips
            open_position_count += strategy_open_positions
            if gate_status in {"bootstrap_pending", "insufficient_samples", "bootstrap_ready"}:
                estimated_round_trip_sample_debt += max(
                    0,
                    required_trade_count - strategy_real_round_trips,
                )

            items.append({
                "strategy_id": sid,
                "status": status,
                "execution_audit_gate_status": gate_status,
                "execution_hard_gate_passed": bool(
                    (acceptance or {}).get("execution_hard_gate_passed")
                ),
                "overall_ready": bool(matrix.get("overall_ready")),
                "native_lineage_ready": bool(matrix.get("native_lineage_ready")),
                "trade_evidence_ready": bool(matrix.get("trade_evidence_ready")),
                "saved_signal_evidence_count": signal_saved,
                "available_signal_evidence_count": signal_available,
                "real_paper_round_trips": strategy_real_round_trips,
                "bootstrap_round_trips": strategy_bootstrap_round_trips,
                "closed_round_trips": strategy_closed_round_trips,
                "open_positions": strategy_open_positions,
                "required_trade_count": required_trade_count,
                "gap_categories": list((acceptance or {}).get("gap_categories") or [])[:8],
                "blockers": list((acceptance or {}).get("blockers") or [])[:8],
                "execution_audit_snapshot_id": (acceptance or {}).get("execution_audit_snapshot_id"),
            })

        blockers: list[str] = []
        sample_blockers: list[str] = []
        if items and available_signal_evidence_count <= 0:
            blockers.append("signal_evidence_unavailable")
        if items and _safe_int(gate_status_counts.get("missing")) > 0:
            blockers.append("execution_audit_gate_missing")
        if items and hard_gate_passed_count <= 0:
            sample_blockers.append("execution_hard_gate_pending")
        if items and trade_evidence_ready_count <= 0:
            sample_blockers.append("trade_evidence_not_ready")

        result_status = "ok" if not errors else "partial"
        if result_status == "ok" and blockers:
            result_status = "needs_remediation"
        elif result_status == "ok" and sample_blockers:
            result_status = "pending_evidence"
        if not items and errors:
            result_status = "error"
        result = {
            "status": result_status,
            "healthy": result_status == "ok",
            "blockers": blockers,
            "sample_blockers": sample_blockers,
            "backfill": backfill,
            "candidate_count": len(unique),
            "execution_evidence_candidate_count": len(execution_scored),
            "awaiting_paper_execution_count": awaiting_paper_execution_count,
            "no_execution_evidence_count": no_execution_evidence_count,
            "selected_count": len(selected),
            "evaluated": len(items),
            "errors": len(errors),
            "limit": limit,
            "status_counts": status_counts,
            "gate_status_counts": gate_status_counts,
            "hard_gate_passed_count": hard_gate_passed_count,
            "overall_ready_count": overall_ready_count,
            "native_lineage_ready_count": native_lineage_ready_count,
            "trade_evidence_ready_count": trade_evidence_ready_count,
            **saved_signal_evidence_count.fields("saved_signal_evidence_count"),
            "available_signal_evidence_count": available_signal_evidence_count,
            **proxy_backfilled_signal_count.fields("proxy_backfilled_signal_count"),
            **compile_stable_signal_count.fields("compile_stable_signal_count"),
            "real_paper_round_trip_count": real_paper_round_trip_count,
            "bootstrap_round_trip_count": bootstrap_round_trip_count,
            "closed_round_trip_count": closed_round_trip_count,
            "open_position_count": open_position_count,
            "estimated_round_trip_sample_debt": estimated_round_trip_sample_debt,
            "items": items[:50],
            "error_items": errors[:20],
        }
        logger.info(
            "IncubationFactory execution audit acceptance: status=%s evaluated=%d "
            "saved_signal_evidence=%s available_signal_evidence=%d hard_gate_passed=%d errors=%d",
            result_status,
            len(items),
            saved_signal_evidence_count.value,
            available_signal_evidence_count,
            hard_gate_passed_count,
            len(errors),
        )
        return result

    async def remediate(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
        acceptance_result: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Optionally remediate execution-audit sample/metric gaps using paper/history data."""
        if self.dry_run:
            return {"status": "skipped", "reason": "dry_run", "evaluated": 0}
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                execution_audit_acceptance_backfill_enabled,
                execution_audit_remediation_batch_limit,
                execution_audit_remediation_enabled,
                execution_audit_remediation_target_trade_count,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed", "evaluated": 0}
        if not execution_audit_remediation_enabled():
            return {"status": "skipped", "reason": "disabled", "evaluated": 0}

        try:
            from akshare_mcp.services.strategy_acceptance_remediation import (
                get_strategy_acceptance_remediation_service,
            )
        except Exception as exc:
            return {
                "status": "skipped",
                "reason": "service_import_failed",
                "error": f"{type(exc).__name__}:{exc}",
                "evaluated": 0,
            }

        items = list(dict(acceptance_result or {}).get("items") or [])
        if not items:
            return {"status": "skipped", "reason": "no_acceptance_items", "evaluated": 0}

        limit = execution_audit_remediation_batch_limit()
        target_trade_count = execution_audit_remediation_target_trade_count()
        service = get_strategy_acceptance_remediation_service()
        run_acceptance = _resolve_db_async_method(db, "run_execution_audit_acceptance")
        backfill = bool(execution_audit_acceptance_backfill_enabled())
        sample_gap_statuses = {"bootstrap_pending", "insufficient_samples", "bootstrap_ready"}
        selected: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            sid = str((item or {}).get("strategy_id") or "").strip()
            gate_status = str((item or {}).get("execution_audit_gate_status") or "").strip()
            if not sid or sid in seen:
                continue
            if gate_status not in sample_gap_statuses and gate_status != "failed_metrics":
                continue
            seen.add(sid)
            selected.append(dict(item or {}))
            if len(selected) >= limit:
                break
        if not selected:
            return {
                "status": "skipped",
                "reason": "no_remediation_candidates",
                "evaluated": 0,
                "candidate_count": len(items),
                "limit": limit,
            }

        actions: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        bootstrap_imported_round_trips = IncubationWriteCount()
        remediation_updated_count = IncubationWriteCount()
        post_acceptance_gate_counts: dict[str, int] = {}
        for item in selected:
            sid = str(item.get("strategy_id") or "").strip()
            gate_status = str(item.get("execution_audit_gate_status") or "").strip()
            action_result = None
            try:
                if gate_status in sample_gap_statuses:
                    action_result = await service.bootstrap_import_strategy(
                        db,
                        sid,
                        target_trade_count=target_trade_count,
                    )
                    action = "bootstrap_import"
                    bootstrap_imported_round_trips.add(action_result, "imported_round_trips", "bootstrap_import")
                else:
                    action_result = await service.remediate_failed_metrics_strategy(db, sid)
                    action = "failed_metrics_remediation"
                    remediation_updated_count.add(action_result, "updated", "failed_metrics_remediation")

                post_acceptance = None
                if run_acceptance is not None:
                    post_acceptance = await run_acceptance(strategy_id=sid, backfill=backfill)
                    post_gate = (
                        str((post_acceptance or {}).get("execution_audit_gate_status") or "").strip()
                        or "missing"
                    )
                    post_acceptance_gate_counts[post_gate] = post_acceptance_gate_counts.get(post_gate, 0) + 1
                actions.append(
                    {
                        "strategy_id": sid,
                        "action": action,
                        "before_gate_status": gate_status,
                        "imported_round_trips": int(action_result.get("imported_round_trips") or 0),
                        "updated": bool(action_result.get("updated")),
                        "post_gate_status": (
                            str((post_acceptance or {}).get("execution_audit_gate_status") or "").strip()
                            if post_acceptance
                            else None
                        ),
                        "post_hard_gate_passed": bool(
                            (post_acceptance or {}).get("execution_hard_gate_passed")
                        ) if post_acceptance else None,
                    }
                )
            except Exception as exc:
                if action_result is None:
                    if gate_status in sample_gap_statuses:
                        bootstrap_imported_round_trips.unknown("bootstrap_import_partial_writes_unknown")
                    else:
                        remediation_updated_count.unknown("failed_metrics_remediation_partial_writes_unknown")
                errors.append({
                    "strategy_id": sid,
                    "gate_status": gate_status,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })

        result_status = "ok" if not errors else "partial"
        if not actions and errors:
            result_status = "error"
        return {
            "status": result_status,
            "candidate_count": len(items),
            "selected_count": len(selected),
            "evaluated": len(actions),
            "errors": len(errors),
            "limit": limit,
            "target_trade_count": target_trade_count,
            **bootstrap_imported_round_trips.fields("bootstrap_imported_round_trips"),
            **remediation_updated_count.fields("remediation_updated_count"),
            "post_acceptance_gate_counts": post_acceptance_gate_counts,
            "items": actions[:50],
            "error_items": errors[:20],
        }

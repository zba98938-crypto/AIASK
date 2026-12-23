"""Persist status, Top-N and run artifacts at the cycle boundary."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .._runtime_toggles import strategy_factory_gate3_record_only_enabled as _gate3_record_only_enabled
from ..factory_execution import FACTORY_ENGINE_VERSION, build_artifact_refs
from ..factory_market_views import build_portfolio_candidate_from_topn
from ..runtime import _call_optional_async
from ..services.cycle_artifacts import record_persistence_failure, apply_run_audit

logger = logging.getLogger(__name__)


async def persist_full_market_topn(
    db,
    results: dict[str, Any],
    *,
    persistence_failures: list[dict[str, Any]],
) -> None:
    topn_payload = dict(results.get("full_market_topn") or {})
    score_rows = [
        dict(item or {}) for item in list(results.get("_full_market_score_rows") or []) if isinstance(item, dict)
    ]
    run_id = str(results.get("run_id") or "").strip()
    trace_id = str(results.get("trace_id") or "").strip() or None
    if not topn_payload or not run_id:
        return

    try:
        portfolio_candidate = build_portfolio_candidate_from_topn(
            topn_payload,
            run_id=run_id,
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.warning(
            "StrategyFactory: failed to build full-market Top N portfolio candidate for run %s: %s",
            run_id,
            exc,
        )
        record_persistence_failure(
            persistence_failures,
            "build_portfolio_candidate_from_topn",
            exc,
            stage="full_market_topn",
        )
        portfolio_candidate = None

    enriched_snapshot = {
        **topn_payload,
        "run_id": run_id,
        "trace_id": trace_id,
        "correlation_id": str(topn_payload.get("correlation_id") or run_id).strip() or run_id,
        "source_action": "factory_run_once",
    }
    if portfolio_candidate is not None:
        enriched_snapshot["portfolio_candidate_id"] = portfolio_candidate.get("id")

    if portfolio_candidate is not None and hasattr(db, "save_strategy") and not _gate3_record_only_enabled():
        try:
            await db.save_strategy(portfolio_candidate)
        except Exception as exc:
            logger.warning(
                "StrategyFactory: failed to persist Top N portfolio candidate for run %s: %s",
                run_id,
                exc,
            )
            record_persistence_failure(
                persistence_failures,
                "save_strategy:topn_portfolio_candidate",
                exc,
                stage="full_market_topn",
            )

    if hasattr(db, "save_strategy_factory_topn_snapshot"):
        try:
            saved_snapshot = await db.save_strategy_factory_topn_snapshot(enriched_snapshot)
            if isinstance(saved_snapshot, dict):
                enriched_snapshot = {**enriched_snapshot, **saved_snapshot}
        except Exception as exc:
            logger.warning(
                "StrategyFactory: failed to persist Top N snapshot for run %s: %s",
                run_id,
                exc,
            )
            record_persistence_failure(
                persistence_failures,
                "save_strategy_factory_topn_snapshot",
                exc,
                stage="full_market_topn",
            )

    if score_rows and hasattr(db, "replace_strategy_factory_full_market_scores"):
        try:
            await db.replace_strategy_factory_full_market_scores(
                run_id=run_id,
                snapshot_id=str(enriched_snapshot.get("snapshot_id") or "").strip() or f"fmt_{run_id}",
                as_of_date=enriched_snapshot.get("as_of_date"),
                trace_id=trace_id,
                correlation_id=enriched_snapshot.get("correlation_id"),
                rows=score_rows,
            )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: failed to persist full-market scores for run %s: %s",
                run_id,
                exc,
            )
            record_persistence_failure(
                persistence_failures,
                "replace_strategy_factory_full_market_scores",
                exc,
                stage="full_market_topn",
            )

    results["full_market_topn"] = enriched_snapshot
    if isinstance(results.get("summary"), dict):
        results["summary"]["full_market_topn"] = enriched_snapshot


async def _save_run(db: Any, payload: dict[str, Any]) -> None:
    """Accept native void writes, positive receipts and the persisted run itself."""
    receipt = await db.save_strategy_factory_run(payload)
    if receipt is None or receipt is True:
        return
    if isinstance(receipt, Mapping):
        run_id = receipt.get("run_id")
        status = str(receipt.get("status") or "").strip().lower()
        negative = any(receipt.get(key) is False for key in ("success", "ok", "persisted", "acknowledged"))
        if run_id and run_id != payload.get("run_id"):
            raise RuntimeError("save_strategy_factory_run returned a different run_id")
        # A stored failed run carries its own error. It is acknowledged when
        # its identity, outcome and error match the submitted record.
        matches = (
            run_id
            and status == payload.get("status")
            and (not receipt.get("error") or receipt["error"] == payload.get("error"))
        )
        if not negative and (
            matches
            or (
                not receipt.get("error")
                and status not in {"failed", "error", "rejected", "denied", "failure"}
                and (not run_id or not status)
            )
        ):
            return
        detail = receipt.get("error") or receipt.get("reason") or receipt.get("message") or status
    else:
        detail = receipt
    raise RuntimeError(f"save_strategy_factory_run rejected: {detail!s}")


async def persist_run_result(
    db,
    results: dict[str, Any],
    *,
    persistence_failures: list[dict[str, Any]],
) -> None:
    await persist_run_artifacts(
        db,
        results,
        persistence_failures=persistence_failures,
    )
    await persist_full_market_topn(
        db,
        results,
        persistence_failures=persistence_failures,
    )
    apply_run_audit(results, persistence_failures=persistence_failures)
    if not hasattr(db, "save_strategy_factory_run"):
        return
    try:
        await _save_run(db, results)
    except Exception as exc:
        logger.warning("StrategyFactory: failed to persist run %s: %s", results.get("run_id"), exc)
        record_persistence_failure(
            persistence_failures,
            "save_strategy_factory_run",
            exc,
            stage="run",
        )
        apply_run_audit(results, persistence_failures=persistence_failures)


async def persist_run_status_marker(
    db,
    *,
    run_id: str,
    status: str,
    started_at,
    execution_mode: str,
    engine_version: str,
    trace_id: str,
    parity_role: str,
    read_only: bool,
    completed_at=None,
    elapsed_seconds: float | None = None,
    error: str | None = None,
    reason: str | None = None,
) -> None:
    if read_only or not hasattr(db, "save_strategy_factory_run"):
        return
    payload = {
        "run_id": str(run_id or "").strip(),
        "trace_id": str(trace_id or "").strip() or None,
        "started_at": started_at.isoformat() if hasattr(started_at, "isoformat") else started_at,
        "completed_at": completed_at.isoformat() if hasattr(completed_at, "isoformat") else completed_at,
        "elapsed_seconds": float(elapsed_seconds or 0.0),
        "status": str(status or "unknown").strip() or "unknown",
        "execution_mode": str(execution_mode or "").strip() or "legacy_primary",
        "engine_version": str(engine_version or "").strip() or FACTORY_ENGINE_VERSION,
        "summary": {
            "trace_id": str(trace_id or "").strip() or None,
            "run_status_marker": str(status or "unknown").strip() or "unknown",
            "parity_role": str(parity_role or "primary").strip() or "primary",
            "read_only": bool(read_only),
            "reason": str(reason or "").strip() or None,
        },
        "stages": {},
        "snapshot_summary": {},
        "artifact_refs": [],
        "parity_result": {},
        "error": error,
    }
    if not payload["run_id"]:
        return
    try:
        await _save_run(db, payload)
    except Exception as exc:
        logger.warning(
            "StrategyFactory: failed to persist run status marker %s for %s: %s",
            payload.get("status"),
            payload.get("run_id"),
            exc,
        )
        raise


async def persist_run_artifacts(
    db,
    results: dict[str, Any],
    *,
    persistence_failures: list[dict[str, Any]],
) -> None:
    artifacts = [dict(item or {}) for item in list(results.get("artifacts") or []) if isinstance(item, dict)]
    if not artifacts:
        return
    if not hasattr(db, "save_strategy_factory_run_artifact"):
        results["artifact_refs"] = build_artifact_refs(artifacts)
        return
    persisted: list[dict[str, Any]] = []
    run_id = str(results.get("run_id") or "").strip()
    for artifact in artifacts:
        try:
            row = await _call_optional_async(
                db,
                "save_strategy_factory_run_artifact",
                {
                    **artifact,
                    "run_id": run_id,
                },
                default=None,
            )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: failed to persist artifact %s for run %s: %s",
                artifact.get("artifact_type"),
                run_id,
                exc,
            )
            record_persistence_failure(
                persistence_failures,
                f"save_strategy_factory_run_artifact:{artifact.get('artifact_type')}",
                exc,
                stage="artifact",
            )
            continue
        if row is not None:
            persisted.append(dict(row))
    results["artifact_refs"] = build_artifact_refs(persisted or artifacts)

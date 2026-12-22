"""Read models shared by the quality session and strategy MCP endpoints."""
from __future__ import annotations

import os
from typing import Any

from .reporting import (
    build_incubation_overview,
    list_quality_reports,
    normalize_quality_report_contract,
    refresh_factory_run_detail_quality_contract,
    refresh_factory_run_summary_quality_contract,
)


def _hydrate_factory_run_artifacts(row: dict, artifacts: list[dict[str, Any]]) -> dict:
    payload = dict(row or {})
    artifact_items = [dict(item or {}) for item in list(artifacts or []) if isinstance(item, dict)]
    artifact_by_type = {
        str(item.get("artifact_type") or "").strip(): dict(item.get("payload_json") or {})
        for item in artifact_items
        if str(item.get("artifact_type") or "").strip()
    }
    if artifact_by_type.get("research_plane"):
        payload["research_plane"] = dict(artifact_by_type.get("research_plane") or {})
    if artifact_by_type.get("governance_plane"):
        payload["governance_plane"] = dict(artifact_by_type.get("governance_plane") or {})
    if artifact_by_type.get("quality_gate"):
        payload["quality_gate"] = dict(artifact_by_type.get("quality_gate") or {})
    if artifact_by_type.get("backtest_report"):
        payload["backtest_report"] = dict(artifact_by_type.get("backtest_report") or {})
    if artifact_by_type.get("shadow_diff"):
        payload["parity_result"] = dict(artifact_by_type.get("shadow_diff") or {})
    if artifact_by_type.get("task_artifact"):
        payload["task_artifact"] = dict(artifact_by_type.get("task_artifact") or {})
    if artifact_by_type.get("candidate_artifact"):
        payload["candidate_artifact"] = dict(artifact_by_type.get("candidate_artifact") or {})
    if artifact_by_type.get("evidence_artifact"):
        payload["evidence_artifact"] = dict(artifact_by_type.get("evidence_artifact") or {})
    if artifact_by_type.get("submission_audit"):
        payload["submission_artifact"] = dict(artifact_by_type.get("submission_audit") or {})
    payload["artifacts"] = artifact_items
    payload["artifact_refs"] = list(payload.get("artifact_refs") or [
        {
            "artifact_type": item.get("artifact_type"),
            "artifact_version": item.get("artifact_version"),
            "payload_hash": item.get("payload_hash"),
            "storage_mode": item.get("storage_mode"),
        }
        for item in artifact_items
    ])
    return payload


def _factory_run_artifact_refs(artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for item in list(artifacts or []):
        if not isinstance(item, dict):
            continue
        artifact_type = str(item.get("artifact_type") or "").strip()
        if not artifact_type:
            continue
        refs.append(
            {
                "id": item.get("id"),
                "run_id": item.get("run_id"),
                "artifact_type": artifact_type,
                "artifact_version": item.get("artifact_version"),
                "payload_hash": item.get("payload_hash"),
                "storage_mode": item.get("storage_mode"),
                "created_at": item.get("created_at"),
            }
        )
    return refs


class StrategyQualityQueries:
    async def runs(self, db, *, limit: int) -> dict:
        rows = await db.list_strategy_factory_runs(limit=limit) if hasattr(db, "list_strategy_factory_runs") else []
        items = [await refresh_factory_run_summary_quality_contract(db, row) for row in rows]
        return {"items": items, "count": len(rows)}

    async def detail(self, db, run_id: str, *, artifact_mode: str = "summary") -> dict | None:
        from strategy_factory.api.market_views import (
            build_research_window_status,
            hydrate_full_market_topn_payload,
        )

        row = await db.get_strategy_factory_run(run_id) if hasattr(db, "get_strategy_factory_run") else None
        if not row:
            return None
        full_artifact_detail_enabled = os.getenv("STRATEGY_FACTORY_ENABLE_FULL_ARTIFACT_DETAIL", "").strip().lower() in {"1", "true", "yes", "on"}
        hydrate_artifacts = artifact_mode == "full" and full_artifact_detail_enabled
        if hydrate_artifacts and hasattr(db, "list_strategy_factory_run_artifacts"):
            artifact_rows = await db.list_strategy_factory_run_artifacts(run_id)
        elif hasattr(db, "list_strategy_factory_run_artifact_refs"):
            artifact_rows = await db.list_strategy_factory_run_artifact_refs(run_id)
        else:
            artifact_rows = []
        artifact_refs = _factory_run_artifact_refs(artifact_rows)
        hydrated_row = _hydrate_factory_run_artifacts(row, artifact_rows) if hydrate_artifacts else dict(row or {})
        detail = await refresh_factory_run_detail_quality_contract(db, hydrated_row)
        research_window = {
            **dict(
                detail.get("research_window")
                or dict(detail.get("summary") or {}).get("research_window")
                or {}
            ),
            **build_research_window_status(detail.get("summary") or {}),
        }
        full_market_topn = dict(
            detail.get("full_market_topn")
            or dict(detail.get("summary") or {}).get("full_market_topn")
            or {}
        )
        if hasattr(db, "get_strategy_factory_topn_snapshot"):
            topn_snapshot = await db.get_strategy_factory_topn_snapshot(run_id)
            if topn_snapshot:
                full_market_topn = {**full_market_topn, **dict(topn_snapshot or {})}
        if full_market_topn and hasattr(db, "count_strategy_factory_full_market_scores"):
            full_market_topn["score_row_count"] = await db.count_strategy_factory_full_market_scores(run_id)
        full_market_topn = hydrate_full_market_topn_payload(full_market_topn)
        detail["research_window"] = research_window
        detail["full_market_topn"] = full_market_topn
        detail["artifact_mode"] = artifact_mode
        detail["artifacts"] = artifact_rows if hydrate_artifacts else artifact_refs
        detail["artifact_refs"] = list(
            artifact_refs
            or detail.get("artifact_refs")
            or hydrated_row.get("artifact_refs")
            or []
        )
        if artifact_mode == "full" and not full_artifact_detail_enabled:
            detail["full_artifact_payload_disabled"] = True
            detail["full_artifact_payload_disabled_reason"] = "STRATEGY_FACTORY_ENABLE_FULL_ARTIFACT_DETAIL is not enabled"
        return detail

    async def review(self, db, sid: str, *, limit: int) -> dict:
        strategy = await db.get_strategy(sid) if hasattr(db, "get_strategy") else None
        strategy_type = str((strategy or {}).get("strategy_type") or "").strip() or None
        reports = [
            normalize_quality_report_contract(
                report,
                strategy_id=sid,
                strategy_type=strategy_type,
                default_review_source="strategy_manager.review_report",
            )
            for report in await list_quality_reports(db, sid, limit=limit)
        ]
        latest = reports[0] if reports else None
        return {**(latest or {}), "reports": reports}

    async def incubation(self, db, sid: str) -> dict | None:
        strategy = await db.get_strategy(sid)
        return await build_incubation_overview(db, strategy) if strategy else None

    async def execution_audit(self, db, sid: str | None) -> dict | None:
        if not hasattr(db, "get_execution_audit_verification"):
            return None
        return await db.get_execution_audit_verification(strategy_id=sid)


quality_queries = StrategyQualityQueries()

"""Load the configured observation cohorts and run lifecycle reviews."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

from .intake import _resolve_db_async_method

logger = logging.getLogger(__name__)


def decode_strategy_candidate(db: Any, row: dict[str, Any]) -> dict[str, Any]:
    decoder = getattr(db, "_decode_strategy_row", None)
    payload = dict(row or {})
    if callable(decoder):
        try:
            return dict(decoder(payload))
        except Exception:
            return payload
    return payload


@dataclass
class IncubationCohortService:
    dry_run: bool = False
    auto_apply_review: bool = True

    async def recompile(self, db: Any) -> dict[str, Any]:
        """P0-b/P1: 对 observe 池(submitted)趋势策略重编译补 compiled_dsl + 测量
        instrument_profile,满足 formal readiness 的样本升级到 formal_incubation。

        默认开启; 设置 INCUBATION_FACTORY_RECOMPILE_REMEDIATION_ENABLED=0 时返回 skipped。
        """
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                recompile_remediation_enabled,
                recompile_remediation_batch_limit,
            )
        except Exception:
            return {"status": "skipped", "reason": "toggle_import_failed"}
        if not recompile_remediation_enabled():
            return {"status": "skipped", "reason": "disabled"}
        try:
            from akshare_mcp.services.strategy_recompile_backfill import (
                backfill_historical_trend_strategies,
            )
            result = await backfill_historical_trend_strategies(
                db,
                statuses=["submitted"],
                limit=recompile_remediation_batch_limit(),
                dry_run=bool(self.dry_run),
                measure_profile=True,
                promote_ready=True,
            )
            result.setdefault("status", "ok")
            logger.info(
                "IncubationFactory recompile remediation: scanned=%d recompiled=%d "
                "promoted_to_formal=%d revision_required=%d updated=%d dry_run=%s",
                int(result.get("scanned") or 0),
                int(result.get("recompiled") or 0),
                int(result.get("promoted_to_formal") or 0),
                int(result.get("revision_required") or 0),
                int(result.get("updated") or 0),
                bool(result.get("dry_run")),
            )
            return result
        except Exception as exc:  # noqa: BLE001 - remediation 失败不得拖垮整轮
            logger.warning("IncubationFactory recompile remediation failed: %s", exc)
            return {"status": "error", "reason": f"{type(exc).__name__}:{exc}"}

    async def incubating(self, db: Any, *, limit: int = 200) -> list[dict[str, Any]]:
        """加载所有孵化中的策略。"""
        if hasattr(db, "list_strategies"):
            return await db.list_strategies("incubating", limit=limit)
        return []

    async def paper(self, db: Any, *, limit: int | None = None) -> list[dict[str, Any]]:
        """DEV-V1 P1: 加载所有 paper observation 候选策略.

        与 _list_incubating 并列,但有独立 LIMIT (默认 50) + 优先级排序 + 反 EXISTS 边界。
        若 INCUBATION_FACTORY_PAPER_INTAKE_ENABLED=0 (默认),返回空列表,行为与改造前完全一致。
        """
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                paper_intake_enabled,
                paper_intake_batch_limit,
            )
        except Exception:
            return []
        if not paper_intake_enabled():
            return []
        for method_name in (
            "list_active_paper_observation_strategies",
            "list_paper_observation_strategies",
        ):
            method = _resolve_db_async_method(db, method_name)
            if method is None:
                continue
            try:
                return await method(limit=paper_intake_batch_limit() if limit is None else limit)
            except Exception as exc:
                logger.warning(
                    "IncubationFactory: %s failed: %s", method_name, exc,
                )
                return []
        return []

    async def diagnostic(self, db: Any, *, limit: int | None = None) -> list[dict[str, Any]]:
        try:
            from akshare_mcp.config._strategy_factory_toggles import (
                diagnostic_intake_enabled,
                diagnostic_intake_batch_limit,
            )
        except Exception:
            return []
        if not diagnostic_intake_enabled():
            return []
        if not hasattr(db, "list_diagnostic_observation_strategies"):
            return []
        try:
            return await db.list_diagnostic_observation_strategies(
                limit=diagnostic_intake_batch_limit() if limit is None else limit,
            )
        except Exception as exc:
            logger.warning(
                "IncubationFactory: list_diagnostic_observation_strategies failed: %s", exc,
            )
            return []

    async def record_diagnostic_processed(
        self,
        db: Any,
        strategy: dict[str, Any],
        verification: dict[str, Any],
        signal_result: dict[str, Any],
    ) -> None:
        if not hasattr(db, "save_strategy_domain_event"):
            return
        try:
            await db.save_strategy_domain_event({
                "strategy_id": strategy.get("id"),
                "aggregate_type": "incubation_factory",
                "aggregate_id": str(strategy.get("id") or ""),
                "event_type": "incubation_factory.diagnostic_observation_processed",
                "source": "incubation_factory_diagnostic",
                "severity": "info",
                "payload": {
                    "strategy_name": strategy.get("name"),
                    "strategy_type": strategy.get("strategy_type"),
                    "stage": "diagnostic",
                    "diagnostic_observation": True,
                    "signals_generated": signal_result.get("signals_generated"),
                    "primary_hit_rate": verification.get("primary_hit_rate"),
                    "primary_skill_lcb": verification.get("primary_skill_lcb"),
                    "coverage_ratio": verification.get("coverage_ratio"),
                },
            })
        except Exception as exc:
            logger.debug("IncubationFactory: diagnostic processed event failed: %s", exc)

    async def run_pipeline(
        self,
        db: Any,
        *,
        strategies: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """运行孵化流水线评估（复用已有实现）。"""
        if self.dry_run:
            return {"count": 0, "auto_promoted": 0, "stage_counts": {}, "items": []}

        try:
            from ..incubation_pipeline import get_strategy_incubation_pipeline_service

            pipeline = get_strategy_incubation_pipeline_service()
            return await pipeline.run_batch(
                db,
                statuses=["incubating"],
                limit=200,
                strategies=strategies,
                source="incubation_factory",
                auto_apply_review=self.auto_apply_review,
            )
        except Exception as exc:
            logger.warning("IncubationFactory: pipeline run failed: %s", exc)
            return {
                "status": "failed", "error": str(exc),
                "count": None, "count_reason": "pipeline_partial_writes_unknown",
                "auto_promoted": None, "auto_promoted_reason": "pipeline_partial_writes_unknown",
                "stage_counts": {}, "items": [],
            }

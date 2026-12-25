"""Pipeline generation, fallback accounting and replay."""
from __future__ import annotations

import asyncio
from typing import Any, Optional
from strategy_factory.api.constants import LLM_FAN_OUT_COUNT, PIPELINE_MODE
from strategy_factory.api.semantic_contract import normalize_research_task_contract

from .strategy_generation.conversion import candidate_to_spec
from .strategy_generation.generation import GenerationRun
from .strategy_generation.reasons import (
    StagedPipelineReason as StagedPipelineReason,
    _build_pipeline_fallback_breakdown,
    classify_staged_pipeline_reason as classify_staged_pipeline_reason,
)
from .strategy_generation.replay import ExperimentReplay
from .strategy_generation.requests import build_stage_request_report
from .strategy_generation.snapshot import _normalize_snapshot_pipeline_candidate
from .strategy_pipeline import get_strategy_pipeline
from .strategy_spec import StrategySpec


class _LLMProxyStrategyGeneratorGenerateMixin(ExperimentReplay):
    @classmethod
    def _pipeline_candidate_to_spec(
        cls, candidate: dict[str, Any], provenance: dict[str, Any],
    ) -> Optional[StrategySpec]:
        return candidate_to_spec(
            candidate, provenance, normalize_candidate=_normalize_snapshot_pipeline_candidate,
            normalize_codes=cls._normalize_code_list,
        )

    async def _generate_via_pipeline(
        self,
        db,
        limit: int = 3,
        snapshot: Optional[dict] = None,
        research_task: Optional[dict[str, Any]] = None,
        timeout_sec: Optional[float] = None,
    ) -> list[StrategySpec]:
        """使用多阶段 Pipeline 生成策略候选。"""
        pipeline = get_strategy_pipeline()
        pipeline_timeout_sec = float(timeout_sec or self._pipeline_run_timeout_sec())
        pipeline_result = await asyncio.wait_for(
            pipeline.run_pipeline(
                db=db,
                snapshot=snapshot or {},
                research_task=research_task,
            ),
            timeout=pipeline_timeout_sec,
        )

        specs: list[StrategySpec] = []
        pipeline_precompile_rejections: list[dict[str, Any]] = []
        pipeline_normalize_rejections: list[dict[str, Any]] = []
        normalized_research_task = (
            normalize_research_task_contract(research_task)
            if isinstance(research_task, dict) and research_task
            else {}
        )
        pipeline_candidate_total = len(pipeline_result.candidates[:limit])
        for candidate in pipeline_result.candidates[:limit]:
            candidate_payload = dict(candidate or {})
            if normalized_research_task and not candidate_payload.get("research_task"):
                candidate_payload["research_task"] = dict(normalized_research_task)
            spec = self._pipeline_candidate_to_spec(candidate_payload, pipeline_result.provenance)
            if spec is not None:
                specs.append(spec)
            elif candidate_payload.get("_generator_precompile_reject_reasons"):
                pipeline_precompile_rejections.append(
                    {
                        "name": str(candidate_payload.get("name") or ""),
                        "strategy_type": str(candidate_payload.get("strategy_type") or ""),
                        "reject_reasons": list(candidate_payload.get("_generator_precompile_reject_reasons") or []),
                    }
                )
            elif candidate_payload.get("_generator_normalize_reject_reason"):
                # P0-C: normalize 清零(原静默盲区)现可归因
                pipeline_normalize_rejections.append(
                    {
                        "name": str(candidate_payload.get("name") or ""),
                        "strategy_type": str(candidate_payload.get("strategy_type") or ""),
                        "reject_reason": str(candidate_payload.get("_generator_normalize_reject_reason") or ""),
                    }
                )
        # P0-C: candidate→spec 漏斗计数,让 specs=[] 时能区分"被 normalize 清零/被 precompile 拒/其他"
        pipeline_candidate_funnel = {
            "candidate_total": pipeline_candidate_total,
            "spec_selected": len(specs),
            "normalize_rejected": len(pipeline_normalize_rejections),
            "precompile_rejected": len(pipeline_precompile_rejections),
            "other_dropped": max(
                0,
                pipeline_candidate_total
                - len(specs)
                - len(pipeline_normalize_rejections)
                - len(pipeline_precompile_rejections),
            ),
        }

        pipeline_provenance = dict(pipeline_result.provenance or {})
        stage_fallback_reasons = dict(pipeline_provenance.get("stage_fallback_reasons") or {})
        pipeline_fallback_counts: dict[str, int] = {}
        for reason in stage_fallback_reasons.values():
            token = str(reason or "fallback").strip() or "fallback"
            pipeline_fallback_counts[token] = pipeline_fallback_counts.get(token, 0) + 1
        # P3 (R7.1, R7.2): structured breakdown of pipeline fallbacks
        # so dashboards can group by stage / by reason / by both.
        # Maps to the StagedPipelineReason enum exposed via
        # `classify_staged_pipeline_reason`.
        pipeline_fallback_breakdown = _build_pipeline_fallback_breakdown(
            stage_fallback_reasons,
            invalid_output_stage_ids=list(
                pipeline_provenance.get("invalid_output_stage_ids") or []
            ),
        )
        self.last_report = {
            'pipeline_mode': 'staged',
            'pipeline_provenance': pipeline_provenance,
            'pipeline_error': pipeline_result.error,
            'pipeline_stage_fallback_reasons': stage_fallback_reasons,
            'pipeline_fallback_counts': pipeline_fallback_counts,
            'pipeline_fallback_breakdown': pipeline_fallback_breakdown,
            'pipeline_invalid_output_stage_ids': list(
                pipeline_provenance.get("invalid_output_stage_ids") or []
            ),
            'selected_count': len(specs),
            'selected_generators': {'pipeline_staged': len(specs)},
            'pipeline_precompile_rejected_count': len(pipeline_precompile_rejections),
            'pipeline_precompile_rejections': pipeline_precompile_rejections[:8],
            'pipeline_normalize_rejected_count': len(pipeline_normalize_rejections),
            'pipeline_normalize_rejections': pipeline_normalize_rejections[:8],
            'pipeline_candidate_funnel': pipeline_candidate_funnel,
            'external_provider': build_stage_request_report(
                pipeline_result.stages,
                selected_count=len(specs),
                pipeline_error=pipeline_result.error,
                provider=getattr(self.external_provider.config, 'provider', None),
                model=getattr(self.external_provider.config, 'model', None),
            ),
        }
        return specs

    async def generate(self, db, limit: int = 3, snapshot: Optional[dict] = None, parent_strategies: Optional[list[dict]] = None, research_task: Optional[dict[str, Any]] = None) -> list[StrategySpec]:
        request = GenerationRun(
            self, db, limit, snapshot, parent_strategies, research_task, PIPELINE_MODE, LLM_FAN_OUT_COUNT,
        )
        return await request.run()

"""Compose typed use cases without importing or registering tools."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .options import _coerce_bool, _env_bool, _filter_market_codes
from .results import ResearchResult


class FactorQueries:
    """The read-only subset required by factory research and scheduler reports."""

    async def candidates(self, options: dict) -> ResearchResult:
        from .candidates import candidate_registry

        return await candidate_registry(kw=options, filter_market_codes=_filter_market_codes)

    async def registry_summary(self, *, codes: list[str], limit: int) -> dict:
        return (await self.candidates({
            "op": "summary", "limit": limit, "market_codes_only": True, "codes": codes,
        })).require_data()

    async def active_pool(self, *, codes: list[str], limit: int) -> dict:
        return (await self.candidates({
            "op": "active_pool", "limit": limit, "market_codes_only": True, "codes": codes,
        })).require_data()

    async def model_lineage(self, *, validation_ids: list[str], generation_ids: list[str], limit: int) -> dict:
        from .lineage import model_lineage

        result = await model_lineage({
            "validation_artifact_ids": validation_ids, "generation_artifact_ids": generation_ids,
            "limit": limit, "market_codes_only": True,
        }, filter_market_codes=_filter_market_codes)
        return result.require_data()


@dataclass(slots=True)
class FactorResearch(FactorQueries):
    db: Any

    async def generate(self, options: dict, *, code: str | None = None) -> ResearchResult:
        from akshare_mcp.services import (
            get_factor_llm_provider, get_factor_research_memory_service, register_artifact_async,
        )
        from ...factor_candidate_compiler import compile_factor_candidate
        from ...factor_prompt_builder import build_factor_mining_prompt
        from ...market_data_sync import run_runtime_data_warmup
        from ..measurements import _sort_klines_ascending
        from .generation import generate_candidates

        return await generate_candidates(
            kw=options, code=code, db=self.db,
            get_factor_llm_provider_fn=get_factor_llm_provider,
            memory_service_factory=get_factor_research_memory_service,
            build_factor_mining_prompt_fn=build_factor_mining_prompt,
            run_runtime_data_warmup_fn=run_runtime_data_warmup,
            register_artifact_async_fn=register_artifact_async,
            missing_kline_fn=lambda *args, **kwargs: [],
            compile_factor_candidate_fn=compile_factor_candidate,
            sort_klines_ascending_fn=_sort_klines_ascending,
            coerce_bool_fn=_coerce_bool, env_bool_fn=_env_bool,
        )

    async def validate(self, options: dict, *, code: str | None = None) -> ResearchResult:
        from akshare_mcp.services import validate_factor_candidate_pipeline
        from .validation import validate_candidate

        return await validate_candidate(
            kw=options, code=code, db=self.db,
            validate_factor_candidate_pipeline_fn=validate_factor_candidate_pipeline,
        )

    async def _validate_step(self, options: dict) -> ResearchResult:
        try:
            return await self.validate(options)
        except Exception as exc:
            return ResearchResult.failure(str(exc))

    async def replay(self, options: dict) -> ResearchResult:
        from .replay import replay_episode

        return await replay_episode(kw=options, validate=self._validate_step)

    async def _replay_step(self, options: dict) -> ResearchResult:
        try:
            return await self.replay(options)
        except Exception as exc:
            return ResearchResult.failure(str(exc))

    async def retrain(self, options: dict) -> ResearchResult:
        from .retraining import execute_retrain

        return await execute_retrain(options, replay=self._replay_step, validate=self._validate_step)

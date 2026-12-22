"""External provider calls, timeouts and error classification."""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

import pandas as pd
from strategy_factory.api.constants import (
    PIPELINE_STAGE_TIMEOUT_SEC,
    PIPELINE_STAGE_TIMEOUTS,
)
from strategy_factory.api.semantic_contract import normalize_research_task_contract

from ..env_loader import load_mcp_env
from .data_pipeline import normalize_klines
from .strategy_llm_provider import StrategyLLMProvider
from .strategy_spec import DEFAULT_CODES, StrategySpec

logger = logging.getLogger(__name__)


class _LLMProxyStrategyGeneratorExternalMixin:
    @staticmethod
    def _dedupe_specs(specs: list[StrategySpec]) -> list[StrategySpec]:
        unique: list[StrategySpec] = []
        seen: set[tuple[str, str]] = set()
        for spec in list(specs or []):
            key = (
                str(spec.strategy_type or ''),
                json.dumps(spec.params or {}, sort_keys=True, ensure_ascii=False, default=str),
            )
            if key in seen:
                continue
            seen.add(key)
            unique.append(spec)
        return unique

    @staticmethod
    def _candidate_payload_looks_normalized(candidate: Optional[dict[str, Any]]) -> bool:
        payload = dict(candidate or {})
        if not payload:
            return False
        if bool(payload.get("_legacy_contract_defaults_applied")):
            return True
        if isinstance(payload.get("params"), dict) and payload.get("params"):
            return True
        required_contract_keys = (
            "portfolio_spec",
            "execution_assumptions",
            "validation_profile",
        )
        if all(isinstance(payload.get(key), dict) and payload.get(key) for key in required_contract_keys):
            return True
        return False

    @staticmethod
    def _pipeline_run_timeout_sec() -> float:
        load_mcp_env(override=False, only_prefixes=("STRATEGY_LLM_",))
        configured = os.getenv('STRATEGY_LLM_PIPELINE_RUN_TIMEOUT_SEC')
        if configured is not None:
            try:
                value = float(configured or 20)
            except Exception:
                value = 20.0
            return max(5.0, min(value, 600.0))

        stage_default = 10.0
        stage_timeouts: dict[str, Any] = {}
        try:
            stage_default = float(PIPELINE_STAGE_TIMEOUT_SEC or 10.0)
            stage_timeouts = dict(PIPELINE_STAGE_TIMEOUTS or {})
        except Exception:
            stage_default = 10.0
            stage_timeouts = {}

        total_stage_budget = 0.0
        for timeout in stage_timeouts.values():
            try:
                total_stage_budget += max(1.0, float(timeout or 0.0))
            except Exception:
                total_stage_budget += max(1.0, stage_default)
        if total_stage_budget <= 0.0:
            total_stage_budget = max(5.0, stage_default * 5.0)

        buffer_sec = max(5.0, min(60.0, total_stage_budget * 0.2))
        return max(5.0, min(total_stage_budget + buffer_sec, 600.0))

    async def _run_external_provider_request(
        self,
        *,
        snapshot: dict[str, Any],
        frame,
        frame_cache: dict[str, pd.DataFrame],
        research_context: dict[str, Any],
        parent_strategies: list[dict[str, Any]],
        history_summary: list[dict[str, Any]],
        research_task: Optional[dict[str, Any]],
        request_limit: int,
        request_index: int,
    ) -> dict[str, Any]:
        try:
            provider_payload = await self.external_provider.generate_candidates(
                snapshot=snapshot or {},
                market_frame=frame,
                research_context=research_context,
                parent_strategies=list(parent_strategies or []),
                history_summary=history_summary,
                research_task=research_task,
                limit=request_limit,
            )
            request_metrics = dict((provider_payload or {}).get('request_metrics') or {})
            analysis = dict((provider_payload or {}).get('analysis') or {})
            raw_candidates = list((provider_payload or {}).get('raw_candidates') or [])
            normalized_candidates = list((provider_payload or {}).get('candidates') or [])
            returned_candidates = raw_candidates or normalized_candidates
            all_specs: list[StrategySpec] = []
            viable_specs: list[StrategySpec] = []
            precompile_rejections: list[dict[str, Any]] = []
            open_dsl_candidate_count = 0
            open_dsl_compiled_candidate_count = 0
            open_dsl_viable_candidate_count = 0
            open_dsl_rejected_count = 0
            open_dsl_rejections: list[dict[str, Any]] = []
            for candidate_index, candidate in enumerate(returned_candidates):
                normalized_candidate = (
                    dict(normalized_candidates[candidate_index] or {})
                    if candidate_index < len(normalized_candidates)
                    else None
                )
                candidate_tags = {
                    str(item or "").strip().lower()
                    for item in list((candidate or {}).get("tags") or [])
                    if str(item or "").strip()
                }
                candidate_generator_mode = str((candidate or {}).get("generator_mode") or "").strip().lower()
                candidate_strategy_type = str((candidate or {}).get("strategy_type") or "").strip().lower()
                open_dsl_candidate = bool(
                    candidate_tags.intersection({"open_dsl", "llm_defined", "llm_defined_dsl", "daily_dsl"})
                    or candidate_generator_mode in {"open_dsl", "llm_defined", "llm_defined_dsl"}
                    or candidate_strategy_type in {"open_dsl", "llm_defined"}
                )
                if open_dsl_candidate:
                    open_dsl_candidate_count += 1
                if isinstance(candidate, dict) and not self._candidate_payload_looks_normalized(normalized_candidate):
                    normalized_candidate = StrategyLLMProvider._normalize_candidate_payload(
                        candidate,
                        research_task=research_task,
                        allow_legacy_contract_defaults=True,
                    )
                spec = self._build_external_candidate_spec(
                    candidate,
                    provider_payload or {},
                    frame_cache,
                    frame,
                    normalized_candidate=normalized_candidate,
                    research_task=research_task,
                )
                if spec is None:
                    reject_reasons = list(
                        candidate.get("_open_dsl_reject_reasons")
                        or ((normalized_candidate or {}).get("_open_dsl_reject_reasons") if isinstance(normalized_candidate, dict) else None)
                        or candidate.get("_normalize_reject_reasons")
                        or candidate.get("_hypothesis_reject_reasons")
                        or candidate.get("_hypothesis_compile_reject_reasons")
                        or candidate.get("_generator_precompile_reject_reasons")
                        or ((normalized_candidate or {}).get("_normalize_reject_reasons") if isinstance(normalized_candidate, dict) else None)
                        or ((normalized_candidate or {}).get("_hypothesis_reject_reasons") if isinstance(normalized_candidate, dict) else None)
                        or ((normalized_candidate or {}).get("_hypothesis_compile_reject_reasons") if isinstance(normalized_candidate, dict) else None)
                        or ((normalized_candidate or {}).get("_generator_precompile_reject_reasons") if isinstance(normalized_candidate, dict) else None)
                        or []
                    )
                    if open_dsl_candidate and reject_reasons:
                        open_dsl_rejected_count += 1
                        if len(open_dsl_rejections) < 8:
                            open_dsl_rejections.append(
                                {
                                    'name': str((candidate or {}).get('name') or ''),
                                    'strategy_type': str((candidate or {}).get('strategy_type') or ''),
                                    'reject_reasons': reject_reasons,
                                }
                            )
                    if reject_reasons and len(precompile_rejections) < 8:
                        precompile_rejections.append(
                            {
                                'name': str((candidate or {}).get('name') or ''),
                                'strategy_type': str((candidate or {}).get('strategy_type') or ''),
                                'reject_reasons': reject_reasons,
                            }
                        )
                    continue
                all_specs.append(spec)
                if str((spec.metadata or {}).get('candidate_lane') or '').strip().lower() == 'l3_open_dsl':
                    open_dsl_compiled_candidate_count += 1
                if self._is_viable_external_spec(spec):
                    viable_specs.append(spec)
                    if str((spec.metadata or {}).get('candidate_lane') or '').strip().lower() == 'l3_open_dsl':
                        open_dsl_viable_candidate_count += 1
            viable_specs.sort(key=self._spec_preflight_score, reverse=True)
            all_specs.sort(key=self._spec_preflight_score, reverse=True)
            non_executable_candidate_count = max(0, len(returned_candidates) - len(all_specs))
            return {
                'status': 'succeeded',
                'request_index': request_index,
                'analysis': analysis,
                'request_report': {
                    'request_index': request_index,
                    'request_limit': request_limit,
                    'status': 'succeeded',
                    'returned_candidate_count': len(returned_candidates),
                    'compiled_candidate_count': len(all_specs),
                    'non_executable_candidate_count': non_executable_candidate_count,
                    'viable_candidate_count': len(viable_specs),
                    'open_dsl_candidate_count': open_dsl_candidate_count,
                    'open_dsl_compiled_candidate_count': open_dsl_compiled_candidate_count,
                    'open_dsl_viable_candidate_count': open_dsl_viable_candidate_count,
                    'open_dsl_rejected_count': open_dsl_rejected_count,
                    'open_dsl_rejections': open_dsl_rejections,
                    'precompile_rejected_count': len(precompile_rejections),
                    'precompile_rejections': precompile_rejections,
                    'candidate_names': [str((item or {}).get('name') or '') for item in returned_candidates[:4]],
                    'candidate_preflight': [
                        {
                            'name': spec.name,
                            'score': self._spec_preflight_score(spec),
                            'entry_count': int(dict(spec.metadata.get('dsl_activity') or {}).get('entry_count') or 0),
                            'exit_count': int(dict(spec.metadata.get('dsl_activity') or {}).get('exit_count') or 0),
                            'target_symbols': list(spec.metadata.get('target_symbols') or []),
                            'preflight_symbol': spec.metadata.get('preflight_symbol'),
                        }
                        for spec in all_specs[:4]
                    ],
                    'analysis': analysis,
                    'request_metrics': request_metrics,
                },
                'successful_without_specs': bool(returned_candidates) and not all_specs,
                'all_specs': all_specs,
                'viable_specs': viable_specs,
                'exception': None,
            }
        except Exception as exc:
            metrics = dict(getattr(exc, 'metrics', {}) or {})
            request_status = str(metrics.get('status') or '').strip().lower()
            if request_status not in {'compatibility_skip', 'cooldown_skip'}:
                request_status = 'failed'
            # 提升可观测性：把 metrics 里的 last_error 文本和首条 attempt 错误拼到日志里。
            # 否则 %r 仅展示 "StrategyLLMRequestError('... after N attempts: ValueError')"
            # 这种没有原因的壳，根因要去翻 stages/run_id 持久化才能拿到。
            last_error_type = metrics.get('last_error_type') or exc.__class__.__name__
            last_error_text = metrics.get('last_error')
            last_status_code = metrics.get('last_error_status_code')
            first_attempt: dict[str, Any] = {}
            attempts_list = metrics.get('attempts') or []
            if isinstance(attempts_list, list) and attempts_list:
                candidate_attempt = attempts_list[0]
                if isinstance(candidate_attempt, dict):
                    first_attempt = candidate_attempt
            first_attempt_error = str(first_attempt.get('error') or '')
            first_attempt_type = str(first_attempt.get('error_type') or '')
            last_error_summary = str(last_error_text or first_attempt_error or '').strip()
            if not last_error_summary:
                last_error_summary = exc.__class__.__name__
            logger.warning(
                'LLMProxyStrategyGenerator external provider failed at request_index=%s limit=%s, '
                'retrying/fallback: %r '
                '| status=%s last_error_type=%s status_code=%s last_error=%r '
                'first_attempt_error_type=%s first_attempt_error=%r',
                request_index,
                request_limit,
                exc,
                request_status,
                last_error_type,
                last_status_code,
                last_error_summary[:300],
                first_attempt_type or last_error_type,
                first_attempt_error[:300],
            )
            return {
                'status': 'failed',
                'request_index': request_index,
                'analysis': {},
                'request_report': {
                    'request_index': request_index,
                    'request_limit': request_limit,
                    'status': request_status,
                    'error_type': metrics.get('last_error_type') or exc.__class__.__name__,
                    'error': metrics.get('last_error') or str(exc) or exc.__class__.__name__,
                    'request_metrics': metrics,
                },
                'successful_without_specs': False,
                'all_specs': [],
                'viable_specs': [],
                'exception': exc,
            }

    async def _frame_from_codes(self, db, codes: list[str], limit: int = 180) -> Optional[pd.DataFrame]:
        for code in list(dict.fromkeys([str(item or '').strip() for item in list(codes or []) if str(item or '').strip()])):
            try:
                klines = await db.get_klines(code, limit=limit)
            except Exception:
                klines = []
            if not klines:
                continue
            frame = pd.DataFrame(normalize_klines(klines))
            if not frame.empty and 'close' in frame.columns:
                return frame.tail(120).copy()
        return None

    @classmethod
    def _build_synthetic_market_frame(cls, research_context: Optional[dict[str, Any]] = None) -> Optional[pd.DataFrame]:
        context = dict(research_context or {})
        task_target_context = dict(context.get('task_target_context') or {})
        targeted_task = bool(
            task_target_context.get('targeted_task')
            or list((context.get('research_task') or {}).get('target_symbols') or [])
        )
        if bool(context.get('blocked_by_target_universe')):
            return None
        if targeted_task:
            target_symbols = set(cls._normalize_code_list([
                task_target_context.get('matched_target_symbols'),
                task_target_context.get('requested_target_symbols'),
                (context.get('research_task') or {}).get('target_symbols'),
            ], limit=8))
            sources = [
                dict(item or {})
                for item in [*list(context.get('symbol_insights') or []), *list(context.get('candidate_universe') or [])]
                if (
                    not target_symbols
                    or str((item or {}).get('code') or '').strip() in target_symbols
                )
            ]
            if not sources:
                return None
        else:
            sources = list(context.get('symbol_insights') or []) + list(context.get('candidate_universe') or [])
        close_values = []
        volume_values = []
        for item in sources:
            try:
                close = float((item or {}).get('close') or 0.0)
            except Exception:
                close = 0.0
            if close <= 0:
                continue
            close_values.append(close)
            try:
                volume = float((item or {}).get('volume') or (item or {}).get('market_cap') or 0.0)
            except Exception:
                volume = 0.0
            volume_values.append(max(volume, 1.0))
            if len(close_values) >= 12:
                break
        if not close_values:
            return None
        rows = max(24, len(close_values) * 4)
        closes = []
        volumes = []
        for idx in range(rows):
            base_close = close_values[idx % len(close_values)]
            drift = 1.0 + ((idx % 6) - 2) * 0.0025
            closes.append(round(base_close * drift, 6))
            base_volume = volume_values[idx % len(volume_values)] if volume_values else 1.0
            volumes.append(float(max(base_volume * (1.0 + ((idx % 5) - 2) * 0.03), 1.0)))
        return pd.DataFrame({
            'open': closes,
            'high': [value * 1.003 for value in closes],
            'low': [value * 0.997 for value in closes],
            'close': closes,
            'volume': volumes,
        })

    async def _build_market_frame(self, db, research_task: Optional[dict[str, Any]] = None) -> Optional[pd.DataFrame]:
        research_task = normalize_research_task_contract(research_task or {})
        target_codes = self._normalize_code_list(research_task.get('target_symbols'))
        target_frame = await self._frame_from_codes(db, target_codes, limit=180)
        if target_frame is not None:
            return target_frame
        if target_codes:
            return None

        primary_codes: list[str] = []
        if hasattr(db, 'list_stock_universe'):
            try:
                rows = await db.list_stock_universe(limit=3, offset=0)
                primary_codes = [str((row or {}).get('code') or '').strip() for row in rows if str((row or {}).get('code') or '').strip()]
            except Exception:
                primary_codes = []
        return await self._frame_from_codes(db, [*primary_codes, *DEFAULT_CODES], limit=180)

    async def _build_symbol_frame_cache(self, db, research_context: Optional[dict[str, Any]] = None, research_task: Optional[dict[str, Any]] = None) -> dict[str, pd.DataFrame]:
        cache: dict[str, pd.DataFrame] = {}
        research_context = dict(research_context or {})
        research_task = normalize_research_task_contract(research_task or {})
        task_target_context = dict(research_context.get('task_target_context') or {})
        targeted_task = bool(task_target_context.get('targeted_task') or list(research_task.get('target_symbols') or []))
        code_sources: list[Any] = [research_task.get('target_symbols')]
        if targeted_task:
            code_sources.extend([
                task_target_context.get('matched_target_symbols'),
                task_target_context.get('candidate_universe_symbols'),
                task_target_context.get('symbol_insight_codes'),
            ])
        else:
            code_sources.extend([
                [item.get('code') for item in list(research_context.get('candidate_universe') or [])],
                [item.get('code') for item in list(research_context.get('symbol_insights') or [])],
            ])
        codes = self._normalize_code_list(code_sources, limit=10)
        for code in codes:
            frame = await self._frame_from_codes(db, [code], limit=180)
            if frame is not None:
                cache[code] = frame
        return cache

    def _candidate_frame_codes(
        self,
        candidate: dict[str, Any],
        research_task: Optional[dict[str, Any]] = None,
    ) -> list[str]:
        research_task = dict(research_task or {})
        return self._normalize_code_list([
            candidate.get('target_symbols'),
            candidate.get('stock_pool'),
            ((candidate.get('dsl') or {}).get('metadata') or {}).get('target_symbols'),
            research_task.get('target_symbols'),
        ], limit=10)

    def _build_external_candidate_spec(
        self,
        candidate: dict[str, Any],
        provider_payload: dict[str, Any],
        frame_cache: dict[str, pd.DataFrame],
        default_frame: Optional[pd.DataFrame],
        normalized_candidate: Optional[dict[str, Any]] = None,
        research_task: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySpec]:
        frame_candidates: list[tuple[str, pd.DataFrame]] = []
        for code in self._candidate_frame_codes(candidate, research_task=research_task):
            frame = frame_cache.get(code)
            if frame is not None and not frame.empty:
                frame_candidates.append((code, frame))
        if not frame_candidates and default_frame is not None and not default_frame.empty:
            frame_candidates.append(('__default__', default_frame))

        best_spec: Optional[StrategySpec] = None
        best_rank: Optional[tuple[float, int, int]] = None
        for code, frame in frame_candidates:
            spec = self._external_candidate_to_spec(candidate, provider_payload or {}, market_frame=frame)
            if spec is None and normalized_candidate:
                spec = self._external_candidate_to_spec(
                    normalized_candidate,
                    provider_payload or {},
                    market_frame=frame,
                )
            if spec is None:
                continue
            metadata = dict(spec.metadata or {})
            metadata['preflight_symbol'] = None if code == '__default__' else code
            spec.metadata = metadata
            activity = dict(metadata.get('dsl_activity') or {})
            rank = (
                self._spec_preflight_score(spec),
                int(min(activity.get('entry_count') or 0, activity.get('exit_count') or 0)),
                int(activity.get('active_days') or 0),
            )
            if best_rank is None or rank > best_rank:
                best_spec = spec
                best_rank = rank
        return best_spec

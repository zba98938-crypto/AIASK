"""每次生成请求独享上下文；短路和降级策略不跨调用共享。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pandas as pd
import time
from typing import Any, Optional

from ..strategy_open_dsl import is_open_dsl_spec_metadata, open_dsl_max_candidates_per_run
from ..strategy_spec import StrategySpec
from .requests import (
    _finalize_external_provider_report,
    _pipeline_report_has_provider_output_format_failure,
)

logger = logging.getLogger(__name__)


class GenerationRun:
    def __init__(self, generator, db, limit, snapshot, parent_strategies, research_task, pipeline_mode, fan_out):
        self.generator = generator
        self.db = db
        self.limit = limit
        self.snapshot = snapshot
        self.parent_strategies = parent_strategies
        self.research_task = research_task
        self.pipeline_mode = pipeline_mode
        self.fan_out = fan_out

    async def run(self) -> list[StrategySpec]:
        blocked = await self.prepare()
        if blocked is not None:
            return blocked
        staged = await self.try_staged()
        if staged is not None:
            return staged
        suppressed = await self.prepare_market()
        if suppressed is not None:
            return suppressed
        await self.request_candidates()
        return self.merge_candidates()

    async def prepare(self) -> list[StrategySpec] | None:
        self.snapshot = self.snapshot or {}
        shared_generation_context = dict(self.snapshot.get('_shared_generation_context') or {})
        if self.parent_strategies is None and shared_generation_context.get('parent_strategies'):
            self.parent_strategies = [dict(item or {}) for item in list(shared_generation_context.get('parent_strategies') or [])]
        self.requested_limit = max(1, min(int(self.limit or 3), 10))
        self.history_summary = [
            dict(item or {})
            for item in list(shared_generation_context.get('history_summary') or [])
        ]
        if not self.history_summary:
            self.history_summary = await self.generator._recent_experiments(self.db, parent_strategies=self.parent_strategies)
        self.research_context = await self.generator._build_research_context(
            self.db,
            self.snapshot,
            parent_strategies=self.parent_strategies,
            history_summary=self.history_summary,
            research_task=self.research_task,
        )
        self.research_context_summary = self.generator._summarize_research_context(self.research_context)
        task_target_context = dict(self.research_context.get('task_target_context') or {})
        target_context_blocked = bool(self.research_context.get('blocked_by_target_universe'))
        self.targeted_research = bool(
            task_target_context.get('targeted_task')
            or self.generator._normalize_code_list((self.research_task or {}).get('target_symbols'))
        )
        allowed_strategy_types = {
            str(item).strip().lower()
            for item in list((self.research_task or {}).get('allowed_strategy_types') or [])
            if str(item).strip()
        }
        allow_target_context_recovery = bool(
            self.generator.external_provider.is_enabled()
            and (
                'dsl_rule' in allowed_strategy_types
                or 'open_dsl' in allowed_strategy_types
                or 'llm_defined' in allowed_strategy_types
            )
        )
        self.recovered_target_frame: Optional[pd.DataFrame] = None
        self.recovered_target_context = False
        # 多阶段 pipeline 路径
        self._pipeline_fallback_reason: Optional[str] = None
        self.skip_monolithic_external_provider = False
        self.monolithic_external_provider_skip_reason: Optional[str] = None
        self.monolithic_after_pipeline_empty = False
        self.suppress_post_pipeline_fallback = False
        self.post_pipeline_suppression_reason: Optional[str] = None
        self.pipeline_run_timeout_sec: Optional[float] = None
        self.pipeline_mode = str(self.pipeline_mode)
        self.pipeline_disabled_by_scheduler = bool((self.research_task or {}).get('disable_pipeline_staged'))
        self.pipeline_disable_reason = str(
            (self.research_task or {}).get('pipeline_staged_skip_reason') or 'generator_mode_cooldown'
        ).strip()
        if self.targeted_research and target_context_blocked and allow_target_context_recovery:
            self.recovered_target_frame = await self.generator._build_market_frame(self.db, research_task=self.research_task)
            if self.recovered_target_frame is not None and not self.recovered_target_frame.empty:
                self.recovered_target_context = True
                target_context_blocked = False
                task_target_context = {
                    **task_target_context,
                    'status': 'recovered_from_explicit_target_frame',
                    'blocked_by_target_universe': False,
                    'matched_target_symbols': list(
                        self.generator._normalize_code_list((self.research_task or {}).get('target_symbols'))
                    ),
                    'candidate_universe_symbols': list(
                        self.generator._normalize_code_list((self.research_task or {}).get('target_symbols'))
                    ),
                }
                self.research_context = {
                    **self.research_context,
                    'blocked_by_target_universe': False,
                    'target_context_status': 'recovered_from_explicit_target_frame',
                    'task_target_context': task_target_context,
                }
                self.research_context_summary = self.generator._summarize_research_context(self.research_context)
            else:
                self.recovered_target_frame = None
        if self.targeted_research and target_context_blocked:
            if self.pipeline_mode == 'staged':
                self._pipeline_fallback_reason = 'target_context_blocked'
            self.report: dict[str, Any] = {
                'requested_limit': self.requested_limit,
                'market_frame_ready': False,
                'market_frame_rows': 0,
                'market_frame_source': 'target_context_blocked',
                'research_context': self.research_context,
                'research_context_summary': self.research_context_summary,
                'external_provider': {
                    'enabled': bool(self.generator.external_provider.is_enabled()),
                    'provider': getattr(self.generator.external_provider.config, 'provider', None),
                    'model': getattr(self.generator.external_provider.config, 'model', None),
                    'status': 'skipped_target_context_blocked',
                    'request_limits': [],
                    'requests': [],
                    'selected_count': 0,
                    'viable_selected_count': 0,
                    'fallback_count': 0,
                    'analysis': {},
                },
                'local_generator': {
                    'status': 'skipped_target_context_blocked',
                    'precompile_rejected_count': 0,
                    'precompile_rejections': [],
                },
                'selected_count': 0,
                'selected_generators': {},
                'research_task': dict(self.research_task or {}),
                'pipeline_run_timeout_sec': None,
            }
            if self._pipeline_fallback_reason:
                self.report['pipeline_staged_fallback_reason'] = self._pipeline_fallback_reason
            self.report['external_provider'] = _finalize_external_provider_report(self.report.get('external_provider'))
            self.generator.last_report = self.report
            return []
        return None

    async def try_staged(self) -> list[StrategySpec] | None:
        if self.pipeline_disabled_by_scheduler and self.pipeline_mode == 'staged':
            self._pipeline_fallback_reason = self.pipeline_disable_reason or 'generator_mode_cooldown'
        elif self.pipeline_mode == 'staged' and self.generator.external_provider.is_enabled():
            self.pipeline_run_timeout_sec = self.generator._pipeline_run_timeout_sec()
            try:
                staged_specs = await self.generator._generate_via_pipeline(
                    db=self.db,
                    limit=self.limit,
                    snapshot=self.snapshot,
                    research_task=self.research_task,
                    timeout_sec=self.pipeline_run_timeout_sec,
                )
                if staged_specs:
                    return staged_specs
                self.classify_empty()
            except asyncio.TimeoutError as exc:
                self._pipeline_fallback_reason = 'pipeline_timeout'
                self.skip_monolithic_external_provider = True
                self.monolithic_external_provider_skip_reason = 'pipeline_timeout'
                logger.warning(
                    'Pipeline staged mode timed out after %.1fs; skipping monolithic external provider and continuing with local fallback: %s',
                    float(self.pipeline_run_timeout_sec or 0.0),
                    exc,
                )
            except Exception as exc:
                self._pipeline_fallback_reason = f'{type(exc).__name__}: {exc}'
                self.suppress_post_pipeline_fallback = True
                self.post_pipeline_suppression_reason = 'pipeline_exception'
                logger.warning('Pipeline staged mode failed: %s; suppressing monolithic/local fallback', exc)
        return None

    def classify_empty(self) -> None:
        self.pipeline_report = dict(getattr(self.generator, 'last_report', None) or {})
        pipeline_fallback_counts = dict(self.pipeline_report.get('pipeline_fallback_counts') or {})
        pipeline_stage_reasons = dict(self.pipeline_report.get('pipeline_stage_fallback_reasons') or {})
        invalid_stage_ids = list(self.pipeline_report.get('pipeline_invalid_output_stage_ids') or [])
        provider_output_format_failed = _pipeline_report_has_provider_output_format_failure(self.pipeline_report)
        pipeline_candidate_funnel = dict(self.pipeline_report.get('pipeline_candidate_funnel') or {})
        pipeline_candidate_total = int(pipeline_candidate_funnel.get('candidate_total') or 0)
        pipeline_normalize_rejected = int(pipeline_candidate_funnel.get('normalize_rejected') or 0)
        pipeline_precompile_rejected = int(pipeline_candidate_funnel.get('precompile_rejected') or 0)
        pipeline_other_dropped = int(pipeline_candidate_funnel.get('other_dropped') or 0)
        if invalid_stage_ids:
            empty_reason = 'invalid_output:' + ','.join(invalid_stage_ids)
        elif pipeline_candidate_total > 0 and pipeline_normalize_rejected >= pipeline_candidate_total:
            empty_reason = 'normalize_rejected'
        elif pipeline_candidate_total > 0 and pipeline_precompile_rejected >= pipeline_candidate_total:
            empty_reason = 'precompile_rejected'
        elif pipeline_candidate_total > 0 and (pipeline_normalize_rejected or pipeline_precompile_rejected):
            empty_reason = 'candidate_contract_rejected'
        elif pipeline_candidate_total > 0 and pipeline_other_dropped >= pipeline_candidate_total:
            empty_reason = 'candidate_dropped'
        else:
            empty_reason = 'no_executable_specs'
        self._pipeline_fallback_reason = f'returned_empty:{empty_reason}'
        allow_empty_monolithic_fallback = str(
            os.getenv('STRATEGY_FACTORY_ALLOW_PIPELINE_EMPTY_MONOLITHIC_FALLBACK', '0') or '0'
        ).strip().lower() in {'1', 'true', 'yes', 'on'}
        skip_empty_monolithic_fallback = str(
            os.getenv('STRATEGY_FACTORY_PIPELINE_EMPTY_SKIP_MONOLITHIC_FALLBACK', '0') or '0'
        ).strip().lower() in {'1', 'true', 'yes', 'on'}
        pipeline_external_provider = dict(self.pipeline_report.get('external_provider') or {})
        provider_failure_tokens = {
            str(item or '').strip().lower()
            for item in [
                *list(pipeline_fallback_counts.keys()),
                *list(pipeline_stage_reasons.values()),
                pipeline_external_provider.get('status'),
                pipeline_external_provider.get('last_error_type'),
            ]
            if str(item or '').strip()
        }
        pipeline_empty_after_provider_failure = any(
            token in {
                'failed',
                'cooldown_skip',
                'provider_cooldown_skip',
                'rate_limited',
                'overloaded',
            }
            or 'timeout' in token
            or token.startswith('http')
            or token.endswith('error')
            for token in provider_failure_tokens
        )
        if provider_output_format_failed:
            self.suppress_post_pipeline_fallback = True
            self.post_pipeline_suppression_reason = 'provider_output_format_failure'
            logger.warning(
                'Pipeline staged mode returned no specs after provider output format failure; '
                'suppressing monolithic/local fallback. reason=%s stage_reasons=%s fallback_counts=%s',
                empty_reason,
                pipeline_stage_reasons,
                pipeline_fallback_counts,
            )
        elif pipeline_empty_after_provider_failure:
            self.skip_monolithic_external_provider = True
            self.monolithic_external_provider_skip_reason = 'staged_pipeline_empty_after_provider_failure'
            logger.warning(
                'Pipeline staged mode returned no specs after provider runtime failures; '
                'skipping monolithic external provider and continuing with local fallback. '
                'reason=%s stage_reasons=%s fallback_counts=%s provider_tokens=%s',
                empty_reason,
                pipeline_stage_reasons,
                pipeline_fallback_counts,
                sorted(provider_failure_tokens),
            )
        elif allow_empty_monolithic_fallback:
            # P1-D: ALLOW=1 是运维主动覆盖,优先级高于默认的 SKIP。
            # 原顺序 SKIP(默认1) 先于 ALLOW 判定 → ALLOW=1 被架空("配了不生效"陷阱)。
            # 现在显式 ALLOW=1 → 走 monolithic 重试(除非 provider 输出格式硬失败)。
            logger.info(
                'Pipeline staged mode returned no specs; ALLOW override → falling back to monolithic. '
                'reason=%s stage_reasons=%s fallback_counts=%s',
                empty_reason,
                pipeline_stage_reasons,
                pipeline_fallback_counts,
            )
            self.monolithic_after_pipeline_empty = True
        elif skip_empty_monolithic_fallback:
            self.skip_monolithic_external_provider = True
            self.monolithic_external_provider_skip_reason = 'staged_pipeline_empty'
            logger.info(
                'Pipeline staged mode returned no specs; skipping monolithic external provider '
                'and continuing with local fallback. reason=%s stage_reasons=%s fallback_counts=%s',
                empty_reason,
                pipeline_stage_reasons,
                pipeline_fallback_counts,
            )
        else:
            # 既不 ALLOW 也不 SKIP → 默认抑制 monolithic/local(保守)
            self.suppress_post_pipeline_fallback = True
            self.post_pipeline_suppression_reason = 'staged_pipeline_empty'
            logger.warning(
                'Pipeline staged mode returned no specs; suppressing monolithic/local fallback. '
                'reason=%s stage_reasons=%s fallback_counts=%s',
                empty_reason,
                pipeline_stage_reasons,
                pipeline_fallback_counts,
            )

    async def prepare_market(self) -> list[StrategySpec] | None:
        self.frame = self.recovered_target_frame
        frame_source = (
            'recovered_explicit_target_frame'
            if self.recovered_target_context and self.frame is not None and not self.frame.empty
            else 'none'
        )
        if self.frame is None or self.frame.empty:
            self.frame = await self.generator._build_market_frame(self.db, research_task=self.research_task)
            frame_source = 'primary_market_frame' if self.frame is not None and not self.frame.empty else 'none'
        self.frame_cache = await self.generator._build_symbol_frame_cache(self.db, research_context=self.research_context, research_task=self.research_task)
        if (self.frame is None or self.frame.empty) and self.frame_cache:
            for cached_frame in self.frame_cache.values():
                if cached_frame is not None and not cached_frame.empty:
                    self.frame = cached_frame.tail(120).copy()
                    frame_source = 'research_context_frame_cache'
                    break
        if self.frame is None or self.frame.empty:
            synthetic_frame = self.generator._build_synthetic_market_frame(self.research_context)
            if synthetic_frame is not None and not synthetic_frame.empty:
                self.frame = synthetic_frame
                frame_source = 'synthetic_research_context_frame'
        self.pipeline_report = dict(getattr(self.generator, 'last_report', None) or {}) if self._pipeline_fallback_reason else {}
        self.report: dict[str, Any] = {
            'requested_limit': self.requested_limit,
            'market_frame_ready': bool(self.frame is not None and not self.frame.empty),
            'market_frame_rows': int(len(self.frame)) if self.frame is not None and not self.frame.empty else 0,
            'market_frame_source': frame_source,
            'research_context': self.research_context,
            'research_context_summary': self.research_context_summary,
            'external_provider': {
                'enabled': bool(self.generator.external_provider.is_enabled()),
                'provider': getattr(self.generator.external_provider.config, 'provider', None),
                'model': getattr(self.generator.external_provider.config, 'model', None),
                'status': 'skipped',
                'request_limits': [],
                'requests': [],
                'selected_count': 0,
                'viable_selected_count': 0,
                'fallback_count': 0,
                'analysis': {},
            },
            'local_generator': {
                'status': 'pending',
                'precompile_rejected_count': 0,
                'precompile_rejections': [],
            },
            'selected_count': 0,
            'selected_generators': {},
            'research_task': dict(self.research_task or {}),
            'pipeline_run_timeout_sec': round(float(self.pipeline_run_timeout_sec or 0.0), 4) if self.pipeline_run_timeout_sec is not None else None,
            'pipeline_staged_fallback_reason': self._pipeline_fallback_reason,
            'pipeline_staged_fallback_counts': dict(self.pipeline_report.get('pipeline_fallback_counts') or {}),
            'pipeline_staged_stage_fallback_reasons': dict(
                self.pipeline_report.get('pipeline_stage_fallback_reasons') or {}
            ),
            'pipeline_staged_invalid_output_stage_ids': list(
                self.pipeline_report.get('pipeline_invalid_output_stage_ids') or []
            ),
            'pipeline_staged_candidate_funnel': dict(self.pipeline_report.get('pipeline_candidate_funnel') or {}),
            'pipeline_staged_normalize_rejections': list(
                self.pipeline_report.get('pipeline_normalize_rejections') or []
            ),
            'pipeline_staged_precompile_rejections': list(
                self.pipeline_report.get('pipeline_precompile_rejections') or []
            ),
            'pipeline_staged_provenance': self.pipeline_report.get('pipeline_provenance'),
            'pipeline_staged_error': self.pipeline_report.get('pipeline_error'),
            'post_pipeline_fallback_suppressed': bool(self.suppress_post_pipeline_fallback),
            'post_pipeline_suppression_reason': self.post_pipeline_suppression_reason,
        }
        if self.report.get('pipeline_staged_candidate_funnel'):
            self.report['external_provider']['pipeline_candidate_funnel'] = dict(
                self.report.get('pipeline_staged_candidate_funnel') or {}
            )
        if self._pipeline_fallback_reason:
            self.report['external_provider']['pipeline_empty_detail'] = self._pipeline_fallback_reason
        self.external_specs: list[StrategySpec] = []
        self.fallback_external_specs: list[StrategySpec] = []
        if self.suppress_post_pipeline_fallback:
            if self.post_pipeline_suppression_reason == 'provider_output_format_failure':
                status = 'failed_output_format'
                error_type = 'ProviderOutputFormatFailure'
                error_text = 'staged pipeline provider output format failed; monolithic/local fallback suppressed for this task'
            elif self.post_pipeline_suppression_reason == 'pipeline_timeout':
                status = 'skipped_after_pipeline_timeout'
                error_type = 'PipelineTimeout'
                error_text = 'staged pipeline timed out; monolithic/local fallback suppressed for this task'
            elif self.post_pipeline_suppression_reason == 'pipeline_exception':
                status = 'failed'
                error_type = 'PipelineFailure'
                error_text = 'staged pipeline failed; monolithic/local fallback suppressed for this task'
            else:
                status = 'non_executable'
                error_type = 'NoExecutableCandidates'
                error_text = 'staged pipeline returned no executable specs; monolithic/local fallback suppressed for this task'
            self.report['external_provider']['status'] = status
            self.report['external_provider']['last_error_type'] = error_type
            self.report['external_provider']['last_error'] = error_text
            self.report['external_provider']['monolithic_fallback_suppressed'] = True
            self.report['external_provider']['local_fallback_suppressed'] = True
            self.report['local_generator']['status'] = 'skipped_after_pipeline_failure'
            self.report['local_generator']['local_fallback_suppressed'] = True
            self.report['external_provider'] = _finalize_external_provider_report(self.report.get('external_provider'))
            self.generator.last_report = self.report
            return []
        return None

    async def request_candidates(self) -> None:
        if self.skip_monolithic_external_provider:
            if self.monolithic_external_provider_skip_reason == 'staged_pipeline_empty':
                self.report['external_provider']['status'] = 'skipped_after_pipeline_empty'
                self.report['external_provider']['last_error_type'] = 'NoExecutableCandidates'
                self.report['external_provider']['last_error'] = (
                    'staged pipeline returned no executable specs; monolithic external provider skipped '
                    'and local fallback allowed for this task'
                )
            elif self.monolithic_external_provider_skip_reason == 'staged_pipeline_empty_after_provider_failure':
                self.report['external_provider']['status'] = 'skipped_after_pipeline_provider_failure'
                self.report['external_provider']['last_error_type'] = 'PipelineProviderFailure'
                self.report['external_provider']['last_error'] = (
                    'staged pipeline returned no executable specs after provider runtime failures; '
                    'monolithic external provider skipped and local fallback allowed for this task'
                )
            else:
                self.report['external_provider']['status'] = 'skipped_after_pipeline_timeout'
                self.report['external_provider']['last_error_type'] = 'PipelineTimeout'
                self.report['external_provider']['last_error'] = 'staged pipeline timed out; monolithic external provider skipped for this task'
            self.report['external_provider']['monolithic_external_provider_skipped'] = True
            self.report['external_provider']['monolithic_external_provider_skip_reason'] = (
                self.monolithic_external_provider_skip_reason or 'pipeline_timeout'
            )
            if self._pipeline_fallback_reason:
                self.report['external_provider']['monolithic_external_provider_skip_detail'] = (
                    self._pipeline_fallback_reason
                )
        elif self.frame is not None and not self.frame.empty and self.generator.external_provider.is_enabled():
            base_request_limit = max(2, min(int(self.limit or 3), 3))
            request_limits = [base_request_limit for _ in range(max(1, min(int(self.fan_out or 1), 4)))]
            self.report['external_provider']['request_limits'] = list(request_limits)
            self.last_exc: Optional[Exception] = None
            self.successful_request_without_specs = False
            self.external_started_at = time.perf_counter()
            request_coros = [
                self.generator._run_external_provider_request(
                    snapshot=self.snapshot,
                    frame=self.frame,
                    frame_cache=self.frame_cache,
                    research_context=self.research_context,
                    parent_strategies=list(self.parent_strategies or []),
                    history_summary=self.history_summary,
                    research_task=self.research_task,
                    request_limit=request_limit,
                    request_index=request_index,
                )
                for request_index, request_limit in enumerate(request_limits, 1)
            ]
            self.request_results = []
            monolithic_timeout_sec: Optional[float] = None
            if self.monolithic_after_pipeline_empty:
                try:
                    monolithic_timeout_sec = float(
                        os.getenv(
                            'STRATEGY_FACTORY_PIPELINE_EMPTY_MONOLITHIC_TIMEOUT_SEC',
                            '20',
                        )
                        or '20'
                    )
                except Exception:
                    monolithic_timeout_sec = 20.0
                monolithic_timeout_sec = max(0.01, min(float(monolithic_timeout_sec), 120.0))
                self.report['external_provider']['monolithic_external_provider_timeout_sec'] = monolithic_timeout_sec
            try:
                if monolithic_timeout_sec is not None:
                    self.request_results = await asyncio.wait_for(
                        asyncio.gather(*request_coros),
                        timeout=monolithic_timeout_sec,
                    )
                else:
                    self.request_results = await asyncio.gather(*request_coros)
            except asyncio.TimeoutError:
                elapsed = round(time.perf_counter() - self.external_started_at, 4)
                self.report['external_provider']['status'] = 'skipped_after_pipeline_empty_monolithic_timeout'
                self.report['external_provider']['last_error_type'] = 'MonolithicFallbackTimeout'
                self.report['external_provider']['last_error'] = (
                    'monolithic external provider timed out after staged pipeline returned no executable specs; '
                    'continuing with local fallback'
                )
                self.report['external_provider']['elapsed_seconds'] = elapsed
                self.report['external_provider']['monolithic_external_provider_timed_out'] = True
                self.report['external_provider']['monolithic_external_provider_skip_reason'] = (
                    'staged_pipeline_empty_monolithic_timeout'
                )
                logger.warning(
                    'Monolithic external provider timed out after staged pipeline empty specs; '
                    'continuing with local fallback. timeout_sec=%.2f elapsed=%.2f',
                    float(monolithic_timeout_sec or 0.0),
                    elapsed,
                )
            self.select_candidates()

    def select_candidates(self) -> None:
        aggregated_viable_specs: list[StrategySpec] = []
        aggregated_all_specs: list[StrategySpec] = []
        for result in sorted(self.request_results, key=lambda item: int(item.get('request_index') or 0)):
            self.report['external_provider']['requests'].append(dict(result.get('request_report') or {}))
            self.successful_request_without_specs = self.successful_request_without_specs or bool(result.get('successful_without_specs'))
            aggregated_viable_specs.extend(list(result.get('viable_specs') or []))
            aggregated_all_specs.extend(list(result.get('all_specs') or []))
            analysis = dict(result.get('analysis') or {})
            if analysis and not self.report['external_provider']['analysis']:
                self.report['external_provider']['analysis'] = analysis
            if result.get('status') == 'failed' and result.get('exception') is not None:
                self.last_exc = result.get('exception')
        aggregated_viable_specs = self.generator._dedupe_specs(sorted(aggregated_viable_specs, key=self.generator._spec_preflight_score, reverse=True))
        aggregated_all_specs = self.generator._dedupe_specs(sorted(aggregated_all_specs, key=self.generator._spec_preflight_score, reverse=True))
        open_dsl_cap = open_dsl_max_candidates_per_run()

        def _apply_open_dsl_cap(specs: list[StrategySpec]) -> tuple[list[StrategySpec], int, int]:
            if open_dsl_cap < 0:
                return list(specs), 0, 0
            capped: list[StrategySpec] = []
            selected_open_dsl = 0
            overflow = 0
            for spec in list(specs or []):
                if is_open_dsl_spec_metadata(dict(spec.metadata or {})):
                    if selected_open_dsl >= open_dsl_cap:
                        overflow += 1
                        continue
                    selected_open_dsl += 1
                capped.append(spec)
            return capped, selected_open_dsl, overflow

        aggregated_viable_specs, open_dsl_viable_selected_count, open_dsl_viable_overflow_count = _apply_open_dsl_cap(
            aggregated_viable_specs
        )
        aggregated_all_specs, _open_dsl_all_selected_count, open_dsl_all_overflow_count = _apply_open_dsl_cap(
            aggregated_all_specs
        )
        if aggregated_viable_specs:
            self.external_specs = aggregated_viable_specs[:self.limit]
            selected_keys = {
                (str(spec.strategy_type or ''), json.dumps(spec.params or {}, sort_keys=True, ensure_ascii=False, default=str))
                for spec in self.external_specs
            }
            self.fallback_external_specs = [
                spec for spec in aggregated_all_specs
                if (
                    str(spec.strategy_type or ''),
                    json.dumps(spec.params or {}, sort_keys=True, ensure_ascii=False, default=str),
                ) not in selected_keys
            ]
        elif aggregated_all_specs:
            self.fallback_external_specs = aggregated_all_specs[:self.limit]
        self.report['external_provider']['elapsed_seconds'] = round(time.perf_counter() - self.external_started_at, 4)
        self.report['external_provider']['viable_selected_count'] = len(self.external_specs)
        self.report['external_provider']['fallback_count'] = len(self.fallback_external_specs)
        self.report['external_provider']['open_dsl_max_candidates_per_run'] = open_dsl_cap
        self.report['external_provider']['open_dsl_viable_selected_count'] = open_dsl_viable_selected_count
        self.report['external_provider']['open_dsl_selected_count'] = sum(
            1 for spec in [*self.external_specs, *self.fallback_external_specs]
            if is_open_dsl_spec_metadata(dict(spec.metadata or {}))
        )
        self.report['external_provider']['open_dsl_overflow_count'] = max(
            open_dsl_viable_overflow_count,
            open_dsl_all_overflow_count,
        )
        if self.external_specs:
            self.report['external_provider']['status'] = 'succeeded'
        elif self.fallback_external_specs:
            self.report['external_provider']['status'] = 'fallback_only'
        elif self.successful_request_without_specs:
            self.report['external_provider']['status'] = 'non_executable'
            self.report['external_provider']['last_error_type'] = 'NoExecutableCandidates'
            self.report['external_provider']['last_error'] = 'external llm returned candidates but none compiled into executable strategies'
        elif self.last_exc is not None:
            self.report['external_provider']['status'] = 'failed'
            last_metrics = dict(getattr(self.last_exc, 'metrics', {}) or {})
            self.report['external_provider']['last_error_type'] = last_metrics.get('last_error_type') or self.last_exc.__class__.__name__
            self.report['external_provider']['last_error'] = last_metrics.get('last_error') or str(self.last_exc) or self.last_exc.__class__.__name__
        if self.generator.external_provider.config.strict and self.last_exc is not None and not self.external_specs and not self.fallback_external_specs:
            self.generator.last_report = self.report
            raise self.last_exc

    def merge_candidates(self) -> list[StrategySpec]:
        if self.frame is None or self.frame.empty:
            selected = (self.external_specs or self.fallback_external_specs)[:self.limit]
            generator_counts: dict[str, int] = {}
            for spec in selected:
                generator_type = str(spec.metadata.get('generator_type') or 'unknown')
                generator_counts[generator_type] = generator_counts.get(generator_type, 0) + 1
            self.report['selected_count'] = len(selected)
            self.report['selected_generators'] = generator_counts
            self.report['external_provider']['selected_count'] = generator_counts.get('external_llm', 0)
            self.report['local_generator']['status'] = 'skipped_no_market_frame'
            self.report['external_provider'] = _finalize_external_provider_report(self.report.get('external_provider'))
            self.generator.last_report = self.report
            return selected
        local_specs: list[StrategySpec] = []
        allow_local_specs = not self.targeted_research or (not self.external_specs and not self.fallback_external_specs)
        if allow_local_specs:
            self.report['local_generator']['status'] = 'running'
            local_limit = self.limit
            if self.targeted_research and str((self.research_task or {}).get('task_source') or '').strip().lower() == 'event_driven':
                local_limit = 1
            raw = self.generator.miner.generate_factor_candidates(self.frame, news_data=None, num_candidates=max(local_limit, 3))
            # B1: 优先按真实 IC 预测力排序(降序),同分/缺 IC 时退回 category 偏好排序。
            # real_ic_abs 由 llm_alpha 因子池真实 IC 评分透传(B2);取不到时为 0,自然落到 category 序。
            def _local_sort_key(item: dict[str, Any]) -> tuple[float, tuple[int, int]]:
                category = str((item or {}).get('category') or 'custom').strip().lower()
                try:
                    ic = float((item or {}).get('real_ic_abs') or 0.0)
                except (TypeError, ValueError):
                    ic = 0.0
                return (-ic, self.generator._local_category_rank(category, research_task=self.research_task))

            raw = sorted(raw, key=_local_sort_key)
            for candidate in raw:
                spec = self.generator._local_candidate_to_spec(candidate, research_task=self.research_task)
                if spec is not None:
                    local_specs.append(spec)
                elif candidate.get("_generator_precompile_reject_reasons"):
                    self.report['local_generator']['precompile_rejected_count'] += 1
                    if len(self.report['local_generator']['precompile_rejections']) < 8:
                        self.report['local_generator']['precompile_rejections'].append(
                            {
                                'name': str(candidate.get('name') or ''),
                                'category': str(candidate.get('category') or ''),
                                'reject_reasons': list(candidate.get("_generator_precompile_reject_reasons") or []),
                            }
                        )
                if len(local_specs) >= local_limit:
                    break
            self.report['local_generator']['status'] = 'succeeded' if local_specs else 'empty'
        else:
            self.report['local_generator']['status'] = 'skipped_external_selected'
        if len(self.external_specs) >= self.limit:
            selected = self.external_specs[:self.limit]
            generator_counts: dict[str, int] = {}
            for spec in selected:
                generator_type = str(spec.metadata.get('generator_type') or 'unknown')
                generator_counts[generator_type] = generator_counts.get(generator_type, 0) + 1
            self.report['selected_count'] = len(selected)
            self.report['selected_generators'] = generator_counts
            self.report['external_provider']['selected_count'] = generator_counts.get('external_llm', 0)
            self.generator.last_report = self.report
            return selected
        merged: list[StrategySpec] = []
        seen = set()
        if self.generator.external_provider.config.strict:
            fallback_order = [*self.external_specs, *self.fallback_external_specs, *local_specs]
        else:
            preferred_external = self.fallback_external_specs[:1]
            remaining_external = self.fallback_external_specs[1:]
            fallback_order = [*self.external_specs, *preferred_external, *local_specs, *remaining_external]
        for spec in fallback_order:
            key = (spec.strategy_type, json.dumps(spec.params or {}, sort_keys=True, ensure_ascii=False, default=str))
            if key in seen:
                continue
            seen.add(key)
            merged.append(spec)
            if len(merged) >= self.limit:
                break
        generator_counts: dict[str, int] = {}
        for spec in merged:
            generator_type = str(spec.metadata.get('generator_type') or 'unknown')
            generator_counts[generator_type] = generator_counts.get(generator_type, 0) + 1
        self.report['selected_count'] = len(merged)
        self.report['selected_generators'] = generator_counts
        self.report['external_provider']['selected_count'] = generator_counts.get('external_llm', 0)
        if self._pipeline_fallback_reason:
            self.report['pipeline_staged_fallback_reason'] = self._pipeline_fallback_reason
            self.pipeline_report = getattr(self.generator, 'last_report', None) or {}
            self.report['pipeline_staged_provenance'] = self.pipeline_report.get('pipeline_provenance')
            self.report['pipeline_staged_error'] = self.pipeline_report.get('pipeline_error')
        self.report['external_provider'] = _finalize_external_provider_report(self.report.get('external_provider'))
        self.generator.last_report = self.report
        return merged

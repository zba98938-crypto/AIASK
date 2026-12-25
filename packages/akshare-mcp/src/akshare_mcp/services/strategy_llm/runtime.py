"""Orchestrate candidate and stage requests under the provider retry budget."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

import httpx
import pandas as pd

from .errors import (
    StrategyLLMProviderCompatibilityError,
    StrategyLLMRequestError,
    StrategyLLMResponseParseError,
)
from .health import RequestHealth
from .streaming import StrategyTransport


class StrategyRuntime(StrategyTransport, RequestHealth):
    def _timeout_for_attempt(self, attempt: int, total_attempts: int) -> float:
        base = max(float(self.config.timeout_sec or 0), 5.0)
        if total_attempts <= 1:
            return base
        if total_attempts == 2:
            schedule = [
                min(base, max(12.0, round(base * 0.6, 4))),
                base,
            ]
        else:
            schedule = [
                min(base, max(12.0, round(base * 0.5, 4))),
                min(base, max(20.0, round(base * 0.75, 4))),
                base,
            ]
        timeout_sec = schedule[min(max(attempt - 1, 0), len(schedule) - 1)]
        return max(5.0, timeout_sec)

    def _request_timeout(self, request_timeout_sec: float) -> httpx.Timeout:
        connect_timeout = max(1.0, min(float(self.config.connect_timeout_sec or request_timeout_sec), request_timeout_sec))
        write_timeout = max(1.0, min(float(self.config.write_timeout_sec or request_timeout_sec), request_timeout_sec))
        pool_timeout = max(1.0, min(float(self.config.pool_timeout_sec or request_timeout_sec), request_timeout_sec))
        return httpx.Timeout(connect=connect_timeout, read=request_timeout_sec, write=write_timeout, pool=pool_timeout)

    def _request_limit_for_attempt(self, limit: int, attempt: int, *, initial_compact_level: int = 0) -> int:
        requested_limit = self._normalize_limit(limit)
        base_reduction = 1 if initial_compact_level >= 1 and requested_limit > 1 else 0
        minimum_limit = 2 if requested_limit >= 2 else 1
        return max(minimum_limit, requested_limit - base_reduction - max(0, attempt - 1))

    @staticmethod
    def _compact_level_for_attempt(attempt: int, total_attempts: int) -> int:
        index = max(int(attempt or 1) - 1, 0)
        if int(total_attempts or 1) <= 1:
            return 0
        if index == 0:
            return 0
        return 2

    def _max_tokens_for_attempt(self, request_limit: int, compact_level: int) -> int:
        base = max(128, int(self.config.max_tokens or 900))
        analysis_budget = 520 if compact_level <= 0 else (360 if compact_level == 1 else 220)
        candidate_budget = max(1, int(request_limit or 1)) * (
            2600 if compact_level <= 0 else (1800 if compact_level == 1 else 1200)
        )
        return max(512, min(base, analysis_budget + candidate_budget))

    def _reasoning_extras(self) -> dict:
        """网关思考等级参数。off/空/未设置返回 {}（不发送额外字段，旧网关行为不变）。"""
        effort = str(getattr(self.config, "reasoning_effort", "") or "").strip().lower()
        if effort in {"", "off", "none", "disabled"}:
            return {}
        return {"reasoning_effort": effort}

    async def generate_candidates(
        self,
        *,
        snapshot: Optional[dict[str, Any]] = None,
        market_frame: Optional[pd.DataFrame] = None,
        research_context: Optional[dict[str, Any]] = None,
        parent_strategies: Optional[list[dict[str, Any]]] = None,
        history_summary: Optional[list[dict[str, Any]]] = None,
        research_task: Optional[dict[str, Any]] = None,
        limit: int = 3,
    ) -> Optional[dict[str, Any]]:
        if not self.is_enabled():
            return None
        await self._ensure_runtime_async_state()

        started_at = time.perf_counter()
        compatibility_metrics = self._active_compatibility_failure()
        if compatibility_metrics is not None:
            raise StrategyLLMRequestError(
                "external llm request skipped during compatibility cooldown",
                metrics={
                    "endpoint": self._endpoint(),
                    "provider": self.config.provider,
                    "model": self.config.model,
                    "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                    **compatibility_metrics,
                    "status": "compatibility_skip",
                },
            )
        connectivity_metrics = self._active_connectivity_failure()
        if connectivity_metrics is not None:
            raise StrategyLLMRequestError(
                "external llm request skipped during connectivity cooldown",
                metrics={
                    "endpoint": self._endpoint(),
                    "provider": self.config.provider,
                    "model": self.config.model,
                    "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                    **connectivity_metrics,
                    "status": "cooldown_skip",
                },
            )
        requested_limit = self._normalize_limit(limit)
        market_summary = self._summarize_market_frame(market_frame)
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        last_exc: Optional[Exception] = None
        attempts = max(1, int(self.config.retry_count or 0) + 1)
        attempt_reports: list[dict[str, Any]] = []
        initial_compact_level, degrade_reason = self._recent_failure_degrade_state()
        initial_prompt_profile = self._prompt_profile_name(initial_compact_level)
        effective_attempts = 1 if degrade_reason in {'recent_timeout', 'recent_overload'} else attempts
        client = self._client
        for attempt in range(1, effective_attempts + 1):
            compact_level = max(initial_compact_level, self._compact_level_for_attempt(attempt, effective_attempts))
            request_limit = self._request_limit_for_attempt(requested_limit, attempt, initial_compact_level=initial_compact_level)
            compact_research_context = self._compact_research_context(research_context, compact_level=compact_level)
            system_prompt, user_prompt = self._build_prompt(
                snapshot or {},
                market_summary,
                compact_research_context,
                list(parent_strategies or []),
                list(history_summary or []),
                request_limit,
                research_task=research_task,
                compact_level=compact_level,
            )
            prompt_profile = self._prompt_profile_name(compact_level)
            request_timeout_sec = self._timeout_for_attempt(attempt, effective_attempts)
            if degrade_reason in {'recent_timeout', 'recent_overload'} and attempt == 1:
                request_timeout_sec = max(request_timeout_sec, min(float(self.config.timeout_sec or request_timeout_sec), 15.0))
            max_tokens = self._max_tokens_for_attempt(request_limit, compact_level)
            payload = {
                "model": self.config.model,
                "temperature": self.config.temperature,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
                "stream": False,
                **self._reasoning_extras(),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            request_started_at = time.perf_counter()
            try:
                async with self._request_semaphore:
                    data, body, content, compatibility_mode = await self._request_and_parse_payload(
                        headers=headers,
                        request_payload=payload,
                        request_kind="generate_candidates",
                        timeout=self._request_timeout(request_timeout_sec),
                    )
                raw_candidates = data.get("candidates") if isinstance(data, dict) else None
                if not isinstance(raw_candidates, list):
                    output_keys = sorted(str(key) for key in list((data or {}).keys())) if isinstance(data, dict) else []
                    exc = ValueError("external llm response missing candidates")
                    exc.metrics = {
                        "output_format_failed": True,
                        "validation_failure_reason": "missing_candidates",
                        "output_keys": output_keys[:20],
                        "parsed_payload_type": type(data).__name__,
                    }
                    raise exc
                analysis = self._normalize_analysis(data.get("analysis") if isinstance(data, dict) else {})
                candidates = []
                for item in raw_candidates:
                    normalized_candidate = self._normalize_candidate_payload(
                        item,
                        research_task=research_task,
                        allow_legacy_contract_defaults=True,
                    )
                    if normalized_candidate is not None:
                        candidates.append(normalized_candidate)
                selected_candidates = candidates[:requested_limit]
                self._record_request_success()
                request_metrics = {
                    "status": "succeeded",
                    "endpoint": self._endpoint(),
                    "provider": self.config.provider,
                    "model": self.config.model,
                    "requested_limit": requested_limit,
                    "attempt_count": attempt,
                    "prompt_profile": prompt_profile,
                    "initial_prompt_profile": initial_prompt_profile,
                    "degrade_reason": degrade_reason,
                    "recent_timeout_streak": self._recent_timeout_streak,
                    "prompt_chars": len(system_prompt) + len(user_prompt),
                    "max_tokens": max_tokens,
                    "response_chars": len(content),
                    "raw_candidate_count": len(raw_candidates),
                    "returned_candidate_count": len(candidates),
                    "selected_candidate_count": len(selected_candidates),
                    "non_executable_candidate_count": max(0, len(raw_candidates) - len(candidates)),
                    "analysis_present": bool(analysis),
                    "analysis_keys": sorted(list(analysis.keys())),
                    "compatibility_mode": compatibility_mode,
                    "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                    "attempts": [*attempt_reports, {
                        "attempt": attempt,
                        "status": "succeeded",
                        "request_limit": request_limit,
                        "timeout_sec": request_timeout_sec,
                        "prompt_profile": prompt_profile,
                        "prompt_chars": len(system_prompt) + len(user_prompt),
                        "max_tokens": max_tokens,
                        "elapsed_seconds": round(time.perf_counter() - request_started_at, 4),
                        "raw_candidate_count": len(raw_candidates),
                        "returned_candidate_count": len(candidates),
                        "non_executable_candidate_count": max(0, len(raw_candidates) - len(candidates)),
                        "analysis_present": bool(analysis),
                        "compatibility_mode": compatibility_mode,
                    }],
                }
                return {
                    "provider": self.config.provider,
                    "model": self.config.model,
                    "prompt": {
                        "system": system_prompt,
                        "user": user_prompt,
                        "profile": prompt_profile,
                    },
                    "raw_candidates": [dict(item or {}) for item in raw_candidates],
                    "raw_response": body,
                    "content": content,
                    "analysis": analysis,
                    "research_context": compact_research_context,
                    "research_task": dict(research_task or {}),
                    "candidates": selected_candidates,
                    "compatibility_mode": compatibility_mode,
                    "request_metrics": request_metrics,
                }
            except StrategyLLMProviderCompatibilityError as exc:
                last_exc = exc
                attempt_reports.append({
                    "attempt": attempt,
                    "status": "compatibility_failed",
                    "request_limit": request_limit,
                    "timeout_sec": request_timeout_sec,
                    "prompt_profile": prompt_profile,
                    "prompt_chars": len(system_prompt) + len(user_prompt),
                    "max_tokens": max_tokens,
                    "degrade_reason": degrade_reason,
                    "initial_prompt_profile": initial_prompt_profile,
                    "elapsed_seconds": round(time.perf_counter() - request_started_at, 4),
                    "error_type": str(dict(getattr(exc, "metrics", {}) or {}).get("last_error_type") or "ProviderCompatibilityError"),
                    "error": self._error_text(exc),
                    "status_code": self._status_code_from_error(exc),
                    **dict(getattr(exc, "metrics", {}) or {}),
                })
                break
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                httpx.ReadError,
                httpx.RemoteProtocolError,
                httpx.HTTPStatusError,
                json.JSONDecodeError,
                StrategyLLMResponseParseError,
                ValueError,
            ) as exc:
                last_exc = exc
                error_metrics = dict(getattr(exc, "metrics", {}) or {})
                attempt_reports.append({
                    "attempt": attempt,
                    "status": "failed",
                    "request_limit": request_limit,
                    "timeout_sec": request_timeout_sec,
                    "prompt_profile": prompt_profile,
                    "prompt_chars": len(system_prompt) + len(user_prompt),
                    "max_tokens": max_tokens,
                    "degrade_reason": degrade_reason,
                    "initial_prompt_profile": initial_prompt_profile,
                    "elapsed_seconds": round(time.perf_counter() - request_started_at, 4),
                    "error_type": self._failure_type(exc),
                    "error": self._error_text(exc),
                    "status_code": self._status_code_from_error(exc),
                    "retry_after_sec": self._retry_after_seconds(exc),
                    **error_metrics,
                })
                if attempt >= attempts or not (
                    isinstance(exc, StrategyLLMResponseParseError) or self._should_retry_request_error(exc)
                ):
                    break
                await asyncio.sleep(
                    self._retry_backoff_delay(
                        attempt,
                        exc,
                        base_delay=float(self.config.retry_backoff_sec or 0.0),
                    )
                )

        if last_exc is not None:
            if isinstance(last_exc, StrategyLLMProviderCompatibilityError):
                self._record_compatibility_failure(last_exc)
            else:
                self._record_request_failure(last_exc)
        metrics = {
            "status": "failed",
            "endpoint": self._endpoint(),
            "provider": self.config.provider,
            "model": self.config.model,
            "requested_limit": requested_limit,
            "initial_prompt_profile": initial_prompt_profile,
            "degrade_reason": degrade_reason,
            "recent_timeout_streak": self._recent_timeout_streak,
            "recent_timeout_cooldown_sec": round(max(self._recent_timeout_cooldown_until - time.monotonic(), 0.0), 4),
            "recent_overload_streak": int(getattr(self, "_recent_overload_streak", 0) or 0),
            "recent_overload_cooldown_sec": round(max(getattr(self, "_recent_overload_cooldown_until", 0.0) - time.monotonic(), 0.0), 4),
            "elapsed_seconds": round(time.perf_counter() - started_at, 4),
            "attempt_count": len(attempt_reports),
            "attempts": attempt_reports,
            "last_error_type": self._failure_type(last_exc) if last_exc else "RuntimeError",
            "last_error_status_code": self._status_code_from_error(last_exc) if last_exc else None,
            "last_error": self._error_text(last_exc or RuntimeError("external llm request failed")),
        }
        if isinstance(last_exc, StrategyLLMProviderCompatibilityError):
            metrics.update(dict(getattr(last_exc, "metrics", {}) or {}))
        elif last_exc is not None:
            metrics.update(dict(getattr(last_exc, "metrics", {}) or {}))
        raise StrategyLLMRequestError(
            f"external llm request failed after {len(attempt_reports)} attempts: {metrics['last_error_type']}",
            metrics=metrics,
        ) from last_exc

    async def call_stage(
        self,
        *,
        stage_id: str,
        input_data: dict[str, Any],
        system_prompt: str,
        max_tokens: int = 500,
        temperature: float = 0.2,
        timeout_sec: Optional[float] = None,
    ) -> dict[str, Any]:
        """Execute a single pipeline stage via the external LLM.

            This reuses the existing HTTP infrastructure (retry, timeout
            degradation, cooldown tracking) but with a much simpler prompt
            structure: a short system prompt + JSON-serialised input data.

            Returns the parsed JSON dict from the LLM response.
            Raises ``StrategyLLMRequestError`` on failure.
            """
        if not self.is_enabled():
            raise StrategyLLMRequestError(
                f"call_stage({stage_id}): LLM provider not enabled",
                metrics={"stage_id": stage_id, "status": "disabled"},
            )
        await self._ensure_runtime_async_state()

        started_at = time.perf_counter()
        stage_timeout = float(timeout_sec or 10.0)
        compatibility_metrics = self._active_compatibility_failure()
        if compatibility_metrics is not None:
            raise StrategyLLMRequestError(
                f"call_stage({stage_id}) skipped during compatibility cooldown",
                metrics={
                    "stage_id": stage_id,
                    "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                    **compatibility_metrics,
                    "status": "compatibility_skip",
                },
            )
        connectivity_metrics = self._active_connectivity_failure()
        if connectivity_metrics is not None:
            raise StrategyLLMRequestError(
                f"call_stage({stage_id}) skipped during connectivity cooldown",
                metrics={
                    "stage_id": stage_id,
                    "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                    **connectivity_metrics,
                    "status": "cooldown_skip",
                },
            )
        _compact_level, degrade_reason = self._recent_failure_degrade_state()
        if degrade_reason in {'recent_timeout', 'recent_overload'}:
            is_overload = degrade_reason == 'recent_overload'
            raise StrategyLLMRequestError(
                f"call_stage({stage_id}) skipped during {'overload' if is_overload else 'timeout'} cooldown",
                metrics={
                    "stage_id": stage_id,
                    "status": "cooldown_skip",
                    "cooldown_reason": degrade_reason,
                    "last_error_type": "RecentOverloadCooldown" if is_overload else "RecentTimeoutCooldown",
                    "recent_timeout_streak": self._recent_timeout_streak,
                    "recent_timeout_cooldown_sec": round(
                        max(self._recent_timeout_cooldown_until - time.monotonic(), 0.0),
                        4,
                    ),
                    "recent_overload_streak": int(getattr(self, "_recent_overload_streak", 0) or 0),
                    "recent_overload_cooldown_sec": round(
                        max(getattr(self, "_recent_overload_cooldown_until", 0.0) - time.monotonic(), 0.0),
                        4,
                    ),
                    "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                },
            )
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

        _STAGE_OUTPUT_CONTRACTS: dict[str, dict[str, Any]] = {
            "event_recognition": {
                "top_level_key": "events",
                "item_required_fields": ["theme_code", "event_type"],
                "item_hint": {
                    "theme_code": "short_theme_id",
                    "event_type": "sector_rotation|policy|earnings|fund_flow|risk",
                    "event_id": "stable_event_id",
                    "title": "brief Chinese event title",
                    "severity": 1,
                    "evidence": ["brief evidence"],
                },
            },
            "theme_propagation": {
                "top_level_key": "themes",
                "item_required_fields": ["theme_code"],
                "item_hint": {
                    "theme_code": "short_theme_id",
                    "theme_name": "brief Chinese theme name",
                    "source_event_id": "event_id when available",
                    "direction": "bullish|bearish|neutral",
                    "confidence": 0.0,
                },
            },
            "exposure_mapping": {
                "top_level_key": "exposures",
                "item_required_fields": ["theme_code", "target_symbols"],
                "item_hint": {
                    "theme_code": "short_theme_id",
                    "target_symbols": ["600519"],
                    "sector": "sector name",
                    "exposure_type": "direct_beneficiary|supply_chain|style_proxy",
                    "weight": 0.0,
                },
            },
            "market_confirmation": {
                "top_level_key": "confirmations",
                "item_required_fields": ["symbol", "confirmed"],
                "item_hint": {
                    "symbol": "600519",
                    "confirmed": True,
                    "theme_code": "short_theme_id",
                    "signal_strength": "weak|moderate|strong",
                    "entry_timing": "immediate|wait|avoid",
                    "risk_level": "low|medium|high",
                },
            },
            "strategy_generation": {
                "top_level_key": "candidates",
                "item_required_fields": ["name", "strategy_type", "target_symbols", "dsl"],
                "item_hint": {
                    "name": "brief Chinese strategy name",
                    "strategy_type": "ma_cross|rsi|breakout|mean_reversion|dsl_rule",
                    "target_symbols": ["600519"],
                    "dsl": {
                        "version": "1.0",
                        "timeframe": "daily",
                        "entry": {"all": []},
                        "exit": {"any": []},
                    },
                    "tags": ["ai_staged"],
                },
            },
        }
        output_contract = _STAGE_OUTPUT_CONTRACTS.get(
            stage_id,
            {
                "top_level_key": "results",
                "item_required_fields": [],
                "item_hint": {},
            },
        )
        user_prompt = "\n".join(
            [
                f"Execute Strategy Factory pipeline stage: {stage_id}.",
                "Return only one valid JSON object. Do not include prose, markdown fences, explanations, or follow-up questions.",
                f"The required top-level key is: {output_contract['top_level_key']}.",
                "Each list item must satisfy item_required_fields. Use [] only when the input has no usable signal.",
                "Output contract:",
                json.dumps(output_contract, ensure_ascii=False, default=str, separators=(",", ":")),
                "Input data:",
                json.dumps(input_data, ensure_ascii=False, default=str, separators=(",", ":")),
            ]
        )
        # PR-AI3: 对 strategy_generation 阶段使用 JSON Schema 约束
        # 2026-05-28 (P0/C): 官方 DeepSeek 不支持 response_format=json_schema(返回
        # "This response_format type is unavailable now" → HTTP 400),改回 json_object,
        # 让 prompt 自带 schema 描述驱动 LLM 输出结构,后续 _try_find_list 兼容降级。
        # 兼容其他 provider(如 OpenAI / Tongyi) 时若需 json_schema 可通过 env 覆盖。
        _response_format: dict[str, Any] = {"type": "json_object"}
        payload = {
            "model": self.config.model,
            "temperature": temperature,
            "max_tokens": max(128, max_tokens),
            "response_format": _response_format,
            "stream": False,
            **self._reasoning_extras(),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        last_exc: Optional[Exception] = None
        attempts = max(1, int(getattr(self.config, "stage_retry_count", 1) or 0) + 1)
        attempt_reports: list[dict[str, Any]] = []

        client = self._client
        for attempt in range(1, attempts + 1):
            request_started_at = time.perf_counter()
            try:
                async with self._request_semaphore:
                    data, _body, _content, _compatibility_mode = await self._request_and_parse_payload(
                        headers=headers,
                        request_payload=payload,
                        request_kind=f"call_stage({stage_id})",
                        timeout=self._request_timeout(stage_timeout),
                    )
                if isinstance(data, list):
                    # LLM 返回了裸数组 — 根据 stage_id 包装成 dict
                    _STAGE_LIST_KEY = {
                        "event_recognition": "events",
                        "theme_propagation": "themes",
                        "exposure_mapping": "exposures",
                        "market_confirmation": "confirmations",
                        "strategy_generation": "candidates",
                    }
                    wrap_key = _STAGE_LIST_KEY.get(stage_id, "results")
                    data = {wrap_key: data}
                if not isinstance(data, dict):
                    raise ValueError(f"call_stage({stage_id}): expected JSON object, got {type(data).__name__}")
                self._record_stage_success()
                return data
            except StrategyLLMProviderCompatibilityError as exc:
                last_exc = exc
                attempt_reports.append({
                    "attempt": attempt,
                    "status": "compatibility_failed",
                    "elapsed_seconds": round(time.perf_counter() - request_started_at, 4),
                    "error_type": str(dict(getattr(exc, "metrics", {}) or {}).get("last_error_type") or "ProviderCompatibilityError"),
                    "error": self._error_text(exc),
                    "status_code": self._status_code_from_error(exc),
                    **dict(getattr(exc, "metrics", {}) or {}),
                })
                break
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                httpx.ReadError,
                httpx.RemoteProtocolError,
                httpx.HTTPStatusError,
                json.JSONDecodeError,
                StrategyLLMResponseParseError,
                ValueError,
            ) as exc:
                last_exc = exc
                attempt_reports.append({
                    "attempt": attempt,
                    "status": "failed",
                    "elapsed_seconds": round(time.perf_counter() - request_started_at, 4),
                    "error_type": self._failure_type(exc),
                    "error": self._error_text(exc),
                    "status_code": self._status_code_from_error(exc),
                    "retry_after_sec": self._retry_after_seconds(exc),
                })
                if attempt >= attempts or not (
                    isinstance(exc, StrategyLLMResponseParseError) or self._should_retry_request_error(exc)
                ):
                    break
                await asyncio.sleep(
                    self._retry_backoff_delay(
                        attempt,
                        exc,
                        base_delay=float(getattr(self.config, "stage_retry_backoff_sec", self.config.retry_backoff_sec) or 0.0),
                    )
                )

        if last_exc is not None:
            if isinstance(last_exc, StrategyLLMProviderCompatibilityError):
                self._record_compatibility_failure(last_exc)
            else:
                self._record_request_failure(last_exc)
        raise StrategyLLMRequestError(
            f"call_stage({stage_id}) failed after {len(attempt_reports)} attempts: {self._error_text(last_exc or RuntimeError('unknown'))}",
            metrics={
                "stage_id": stage_id,
                "status": "failed",
                "elapsed_seconds": round(time.perf_counter() - started_at, 4),
                "attempt_count": len(attempt_reports),
                "attempts": attempt_reports,
                "last_error_type": (self._failure_type(last_exc) if last_exc else "RuntimeError"),
                "last_error_status_code": self._status_code_from_error(last_exc) if last_exc else None,
                "last_error": self._error_text(last_exc or RuntimeError("unknown")),
                "recent_timeout_streak": self._recent_timeout_streak,
                "recent_timeout_cooldown_sec": round(max(self._recent_timeout_cooldown_until - time.monotonic(), 0.0), 4),
                "recent_overload_streak": int(getattr(self, "_recent_overload_streak", 0) or 0),
                "recent_overload_cooldown_sec": round(max(getattr(self, "_recent_overload_cooldown_until", 0.0) - time.monotonic(), 0.0), 4),
                **(dict(getattr(last_exc, "metrics", {}) or {}) if isinstance(last_exc, StrategyLLMProviderCompatibilityError) else {}),
            },
        ) from last_exc

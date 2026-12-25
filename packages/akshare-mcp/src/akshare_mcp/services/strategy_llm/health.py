"""Classify request failures, calculate retry delays and track cooldowns."""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)


class RequestHealth:
    @staticmethod
    def _is_timeout_like_error(exc: Exception) -> bool:
        return isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError))

    @staticmethod
    def _is_connectivity_error(exc: Exception) -> bool:
        return isinstance(exc, httpx.ConnectError)

    @staticmethod
    def _status_code_from_error(exc: Exception) -> Optional[int]:
        try:
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            return int(status_code) if status_code is not None else None
        except Exception as _swallowed:
            logger.warning("reading strategy LLM failure metadata: %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None

    @staticmethod
    def _is_overload_status_code(status_code: Optional[int]) -> bool:
        return int(status_code or 0) in {429, 502, 503, 504, 529}

    def _is_overload_like_error(self, exc: Exception) -> bool:
        return self._is_overload_status_code(self._status_code_from_error(exc))

    def _failure_type(self, exc: Exception) -> str:
        status_code = self._status_code_from_error(exc)
        return f"HTTP{status_code}" if status_code else exc.__class__.__name__

    @staticmethod
    def _retry_after_seconds(exc: Exception) -> Optional[float]:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if headers is None:
            return None
        raw = headers.get("Retry-After") or headers.get("retry-after")
        if raw in (None, ""):
            return None
        try:
            return max(0.0, float(raw))
        except Exception as _swallowed:
            logger.warning("reading strategy LLM failure metadata: %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None

    def _retry_backoff_delay(self, attempt: int, exc: Exception, *, base_delay: float, max_delay: float = 15.0) -> float:
        retry_after = self._retry_after_seconds(exc)
        if retry_after is not None:
            return min(max(retry_after, base_delay), max_delay)
        multiplier = 2.0 if self._is_overload_like_error(exc) else (1.5 if self._is_timeout_like_error(exc) else 1.0)
        delay = max(0.0, float(base_delay or 0.0)) * max(1.0, multiplier * (2 ** max(int(attempt) - 1, 0)))
        return min(delay, max_delay)

    def _should_retry_request_error(self, exc: Exception) -> bool:
        return self._is_timeout_like_error(exc) or self._is_overload_like_error(exc)

    def _active_compatibility_failure(self) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        cooldown_until = float(getattr(self, "_compatibility_cooldown_until", 0.0) or 0.0)
        metrics = dict(getattr(self, "_last_compatibility_failure_metrics", {}) or {})
        if not metrics:
            return None
        if cooldown_until > 0 and cooldown_until <= now:
            self._compatibility_cooldown_until = 0.0
            self._last_compatibility_failure_metrics = {}
            return None
        if cooldown_until > 0:
            metrics["compatibility_cooldown_sec"] = round(max(cooldown_until - now, 0.0), 4)
        return metrics

    def _active_connectivity_failure(self) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        cooldown_until = float(getattr(self, "_recent_connectivity_cooldown_until", 0.0) or 0.0)
        minimal_streak = max(1, int(getattr(self.config, "recent_connectivity_minimal_streak", 3) or 3))
        streak = int(getattr(self, "_recent_connectivity_streak", 0) or 0)
        if cooldown_until > 0 and cooldown_until <= now:
            self._recent_connectivity_streak = 0
            self._recent_connectivity_cooldown_until = 0.0
            return None
        if streak < minimal_streak or cooldown_until <= 0:
            return None
        return {
            "cooldown_reason": "recent_connectivity",
            "recent_connectivity_streak": streak,
            "recent_connectivity_cooldown_sec": round(max(cooldown_until - now, 0.0), 4),
            "last_error_type": self._last_failure_type or "ConnectError",
            "last_error_status_code": self._last_failure_status_code,
        }

    @staticmethod
    def _is_empty_200_compatibility_metrics(metrics: Optional[dict[str, Any]]) -> bool:
        payload = dict(metrics or {})
        error_text = str(payload.get("last_error") or "").strip().lower()
        return bool(payload.get("empty_200_response")) or "missing extractable content" in error_text

    def _append_recent_request_outcome(
        self,
        *,
        status: str,
        compatibility_failed: bool = False,
        empty_200_response: bool = False,
    ) -> None:
        from collections import deque

        outcomes = getattr(self, "_recent_request_outcomes", None)
        if not isinstance(outcomes, deque):
            outcomes = deque(maxlen=12)
            self._recent_request_outcomes = outcomes
        outcomes.append(
            {
                "status": str(status or "").strip().lower() or "unknown",
                "compatibility_failed": bool(compatibility_failed),
                "empty_200_response": bool(empty_200_response),
            }
        )
    def get_health_snapshot(self) -> dict[str, Any]:
        active_compatibility = self._active_compatibility_failure()
        _compact_level, recent_failure_reason = self._recent_failure_degrade_state()
        outcomes = list(getattr(self, "_recent_request_outcomes", []) or [])
        recent_request_count = len(outcomes)
        compatibility_failure_count = sum(
            1 for item in outcomes if bool(dict(item or {}).get("compatibility_failed"))
        )
        effective_response_count = sum(
            1 for item in outcomes if str(dict(item or {}).get("status") or "").strip().lower() == "succeeded"
        )
        empty_200_response_count = sum(
            1 for item in outcomes if bool(dict(item or {}).get("empty_200_response"))
        )
        compatibility_failure_ratio = (
            round(compatibility_failure_count / recent_request_count, 4) if recent_request_count else 0.0
        )
        effective_response_ratio = (
            round(effective_response_count / recent_request_count, 4) if recent_request_count else 0.0
        )
        scheduler_should_disable = False
        scheduler_skip_reason = None
        connectivity_failure = self._active_connectivity_failure()
        if connectivity_failure is not None:
            scheduler_should_disable = True
            scheduler_skip_reason = "connectivity_cooldown_active"
        elif active_compatibility is not None:
            scheduler_should_disable = True
            scheduler_skip_reason = "compatibility_cooldown_active"
        elif recent_failure_reason == "recent_overload":
            scheduler_should_disable = True
            scheduler_skip_reason = "overload_cooldown_active"
        elif recent_failure_reason == "recent_timeout":
            scheduler_should_disable = True
            scheduler_skip_reason = "timeout_cooldown_active"
        elif recent_request_count >= 2 and compatibility_failure_ratio >= 0.5:
            scheduler_should_disable = True
            scheduler_skip_reason = "compatibility_failure_ratio_high"
        elif empty_200_response_count > 0 and effective_response_ratio < 0.34:
            scheduler_should_disable = True
            scheduler_skip_reason = "empty_200_false_success_detected"
        if scheduler_should_disable:
            health_status = "blocked"
        elif recent_request_count <= 0 and active_compatibility is None and not self._last_failure_type:
            health_status = "unknown"
        elif compatibility_failure_count > 0 or effective_response_ratio < 1.0:
            health_status = "degraded"
        else:
            health_status = "healthy"
        return {
            "health_status": health_status,
            "recent_request_count": recent_request_count,
            "compatibility_failure_count": compatibility_failure_count,
            "effective_response_count": effective_response_count,
            "empty_200_response_count": empty_200_response_count,
            "compatibility_failure_ratio": compatibility_failure_ratio,
            "effective_response_ratio": effective_response_ratio,
            "connectivity_cooldown_active": connectivity_failure is not None,
            "connectivity_cooldown_sec": (
                connectivity_failure.get("recent_connectivity_cooldown_sec") if connectivity_failure else 0.0
            ),
            "recent_connectivity_streak": (
                connectivity_failure.get("recent_connectivity_streak")
                if connectivity_failure
                else int(getattr(self, "_recent_connectivity_streak", 0) or 0)
            ),
            "compatibility_cooldown_active": active_compatibility is not None,
            "compatibility_cooldown_sec": (
                active_compatibility.get("compatibility_cooldown_sec") if active_compatibility else 0.0
            ),
            "recent_timeout_streak": self._recent_timeout_streak,
            "recent_timeout_cooldown_active": recent_failure_reason == "recent_timeout",
            "recent_timeout_cooldown_sec": round(max(self._recent_timeout_cooldown_until - time.monotonic(), 0.0), 4),
            "recent_overload_streak": int(getattr(self, "_recent_overload_streak", 0) or 0),
            "recent_overload_cooldown_active": recent_failure_reason == "recent_overload",
            "recent_overload_cooldown_sec": round(max(getattr(self, "_recent_overload_cooldown_until", 0.0) - time.monotonic(), 0.0), 4),
            "scheduler_should_disable": scheduler_should_disable,
            "scheduler_skip_reason": scheduler_skip_reason,
            "last_error_type": self._last_failure_type,
            "last_error_status_code": self._last_failure_status_code,
        }

    def _recent_failure_degrade_state(self) -> tuple[int, Optional[str]]:
        initial_level = max(0, min(int(self.config.initial_compact_level or 0), 2))
        now = time.monotonic()
        if self._recent_timeout_cooldown_until > 0 and self._recent_timeout_cooldown_until <= now:
            self._recent_timeout_streak = 0
            self._recent_timeout_cooldown_until = 0.0
        if getattr(self, "_recent_overload_cooldown_until", 0.0) > 0 and self._recent_overload_cooldown_until <= now:
            self._recent_overload_streak = 0
            self._recent_overload_cooldown_until = 0.0
        if self._recent_timeout_streak >= max(1, int(self.config.recent_timeout_minimal_streak or 1)) and self._recent_timeout_cooldown_until > now:
            return max(initial_level, 2), 'recent_timeout'
        if getattr(self, "_recent_overload_streak", 0) >= max(1, int(getattr(self.config, "recent_overload_minimal_streak", 3) or 3)) and getattr(self, "_recent_overload_cooldown_until", 0.0) > now:
            return max(initial_level, 2), 'recent_overload'
        return initial_level, None

    def _record_request_failure(self, exc: Exception) -> None:
        self._last_failure_type = self._failure_type(exc)
        self._last_failure_status_code = self._status_code_from_error(exc)
        self._append_recent_request_outcome(status="failed")
        if self._is_connectivity_error(exc):
            self._recent_connectivity_streak = int(getattr(self, "_recent_connectivity_streak", 0) or 0) + 1
            self._recent_connectivity_cooldown_until = time.monotonic() + max(
                0.0,
                float(getattr(self.config, "recent_connectivity_cooldown_sec", 120.0) or 0.0),
            )
            self._recent_timeout_streak += 1
            self._recent_timeout_cooldown_until = time.monotonic() + max(0.0, float(self.config.recent_timeout_cooldown_sec or 0.0))
        elif self._is_timeout_like_error(exc):
            self._recent_timeout_streak += 1
            self._recent_timeout_cooldown_until = time.monotonic() + max(0.0, float(self.config.recent_timeout_cooldown_sec or 0.0))
        elif self._is_overload_like_error(exc):
            self._recent_overload_streak = int(getattr(self, "_recent_overload_streak", 0) or 0) + 1
            retry_after = self._retry_after_seconds(exc)
            cooldown_sec = max(
                float(getattr(self.config, "recent_overload_cooldown_sec", 120.0) or 0.0),
                float(retry_after or 0.0),
            )
            self._recent_overload_cooldown_until = time.monotonic() + max(0.0, cooldown_sec)

    def _record_compatibility_failure(self, exc: Exception) -> None:
        metrics = dict(getattr(exc, "metrics", {}) or {})
        self._last_failure_type = str(metrics.get("last_error_type") or exc.__class__.__name__)
        self._last_failure_status_code = self._status_code_from_error(exc)
        empty_200_response = self._is_empty_200_compatibility_metrics(
            {
                **metrics,
                "last_error": metrics.get("last_error") or self._error_text(exc),
                "empty_200_response": metrics.get("empty_200_response"),
            }
        )
        self._last_compatibility_failure_metrics = {
            "status": "compatibility_failed",
            "last_error_type": self._last_failure_type,
            "last_error": self._error_text(exc),
            "empty_200_response": empty_200_response,
            **metrics,
        }
        self._append_recent_request_outcome(
            status="compatibility_failed",
            compatibility_failed=True,
            empty_200_response=empty_200_response,
        )
        # P1-E: 加 streak 门 + 分级,避免"单次兼容失败即锁 5 分钟"(病灶 E)。
        # 原逻辑单次失败即写 compatibility_cooldown_sec(默认300s)冷却,过激。
        # 现在:连续兼容失败累计到 minimal_streak 才进冷却;empty_200(疑似假成功,
        # 比硬兼容错误更软)单独宽容——要求更高 streak。成功会清零 streak(见 _record_request_success)。
        self._compatibility_streak = int(getattr(self, "_compatibility_streak", 0) or 0) + 1
        minimal_streak = max(1, int(getattr(self.config, "compatibility_minimal_streak", 3) or 3))
        if empty_200_response:
            # empty_200 多为上游瞬时空响应,放宽到 2 倍 streak 才冷却
            minimal_streak = minimal_streak * 2
        cooldown_sec = max(0.0, float(getattr(self.config, "compatibility_cooldown_sec", 120.0) or 120.0))
        if self._compatibility_streak >= minimal_streak and cooldown_sec > 0:
            self._compatibility_cooldown_until = time.monotonic() + cooldown_sec
        else:
            # 未达 streak 门:不锁,留给下次请求重试(单次抖动不静默关停 LLM)
            self._compatibility_cooldown_until = 0.0

    def _record_request_success(self) -> None:
        self._recent_timeout_streak = 0
        self._recent_timeout_cooldown_until = 0.0
        self._recent_connectivity_streak = 0
        self._recent_connectivity_cooldown_until = 0.0
        self._recent_overload_streak = 0
        self._recent_overload_cooldown_until = 0.0
        self._last_failure_type = None
        self._last_failure_status_code = None
        self._compatibility_cooldown_until = 0.0
        self._compatibility_streak = 0
        self._last_compatibility_failure_metrics = {}
        self._append_recent_request_outcome(status="succeeded")

    def _record_stage_success(self) -> None:
        self._recent_connectivity_streak = 0
        self._recent_connectivity_cooldown_until = 0.0
        self._last_failure_type = None
        self._last_failure_status_code = None
        self._compatibility_cooldown_until = 0.0
        self._compatibility_streak = 0
        self._last_compatibility_failure_metrics = {}
        self._append_recent_request_outcome(status="succeeded")

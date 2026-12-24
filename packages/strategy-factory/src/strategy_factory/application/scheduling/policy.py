"""Clock, window, queue pressure and research limits captured at their scheduling boundaries."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from ...domain import constants as defaults

try:
    MARKET_TIMEZONE: tzinfo = ZoneInfo(os.getenv("STRATEGY_MARKET_TIMEZONE", "").strip() or "Asia/Shanghai")
except (KeyError, ValueError):
    MARKET_TIMEZONE = timezone(timedelta(hours=8))


class TradingDays(Protocol):
    def is_trading_day(self, day: date) -> bool: ...


def flag(*names: str, default: bool = False) -> bool:
    for name in names:
        value = str(os.getenv("STRATEGY_FACTORY_" + name) or "").strip().lower()
        if value in {"1", "true", "yes", "y", "on"}:
            return True
        if value in {"0", "false", "no", "n", "off"}:
            return False
    return default


def seconds(name: str, default: float, lower: float = 0, upper: float = float("inf")) -> float:
    try:
        value = float(os.getenv("STRATEGY_FACTORY_" + name) or default)
    except ValueError:
        value = default
    return max(lower, min(value, upper))


def _configured_run_time() -> time:
    try:
        parts = defaults.FACTORY_DAILY_RUN_TIME.split(":")
        return time(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError):
        return time(19)


@dataclass(frozen=True, slots=True, kw_only=True)
class SchedulingPolicy:
    calendar: TradingDays
    timezone: tzinfo = MARKET_TIMEZONE
    mode: str = "continuous"
    run_time: time = time(19)
    startup_delay: float = defaults.AUTONOMY_STARTUP_DELAY_SEC
    market_interval: float = defaults.FACTORY_MARKET_HOURS_INTERVAL_SEC
    off_hours_interval: float = defaults.FACTORY_OFF_HOURS_INTERVAL_SEC
    non_trading_interval: float = 7200
    adaptive: bool = True
    matrix_enabled: bool = defaults.STOCK_STRATEGY_MATRIX_ENABLED
    matrix_window: str = defaults.STOCK_STRATEGY_MATRIX_RUN_WINDOW
    daily_limit: int = defaults.FACTORY_MAX_DAILY_RUNS
    max_failures: int = 5
    circuit_backoff: float = 1800
    failure_backoff: float = defaults.FACTORY_ERROR_BACKOFF_SEC
    max_error_backoff: float = 1800

    @classmethod
    def from_env(cls, calendar: TradingDays, run_time: time | None = None) -> SchedulingPolicy:
        return cls(
            calendar=calendar,
            mode="daily" if defaults.FACTORY_SCHEDULE_MODE == "daily" else "continuous",
            run_time=run_time or _configured_run_time(),
            non_trading_interval=seconds("NON_TRADING_DAY_INTERVAL_SEC", 7200),
            adaptive=flag("ADAPTIVE_INTERVAL_ENABLED", default=True),
            max_failures=int(seconds("MAX_CONSECUTIVE_FAILURES", 5, 1)),
            circuit_backoff=seconds("CIRCUIT_OPEN_BACKOFF_SEC", 1800),
            max_error_backoff=seconds("ERROR_BACKOFF_MAX_SEC", 1800),
        )

    def local(self, now: datetime) -> datetime:
        return now.astimezone(self.timezone) if now.tzinfo else now.replace(tzinfo=self.timezone)

    def is_market_hours(self, now: datetime) -> bool:
        current = self.local(now)
        return current.weekday() < 5 and time(9, 30) <= current.time() < time(15)

    def bulk_window(self, now: datetime) -> dict[str, Any]:
        period = "market_hours" if self.is_market_hours(now) else "off_hours"
        window = str(self.matrix_window or "always").strip().lower() or "always"
        active = self.matrix_enabled and window in {"always", period}
        return {
            "configured_enabled": self.matrix_enabled,
            "run_window": window,
            "run_window_active": active,
            "current_period": period,
            "skip_reason": None if active else ("outside_run_window" if self.matrix_enabled else "disabled"),
        }

    def next_wait(self, now: datetime, *, cycle_count: int, recent_submissions: float | None) -> float:
        """Measure continuous intervals from completion, and daily runs from local calendar boundaries."""
        if cycle_count == 0:
            return self.startup_delay
        current = self.local(now)
        if self.mode == "daily":
            target = datetime.combine(current.date(), self.run_time, tzinfo=self.timezone)
            if target <= current:
                target += timedelta(days=1)
            for _ in range(15):
                if self.calendar.is_trading_day(target.date()):
                    break
                target += timedelta(days=1)
            return (target - current).total_seconds()
        if not self.calendar.is_trading_day(current.date()):
            return self.non_trading_interval
        if not self.is_market_hours(current):
            return self.off_hours_interval
        base = self.market_interval
        if self.adaptive and recent_submissions is not None:
            if 0 <= recent_submissions < 1:
                return min(base * 1.5, base + 360)
            if recent_submissions > 5:
                return max(base * 0.75, 120)
        return base

    def retry_wait(self, failures: int, *, jitter: float) -> float:
        interval = min(self.failure_backoff * 2 ** min(max(failures - 1, 0), 63), self.max_error_backoff)
        return max(30.0, interval * (1 + jitter))


@dataclass(frozen=True, slots=True, kw_only=True)
class DispatchLimits:
    parallel: bool = False
    max_concurrency: int = 1
    run_timeout: float = 1800
    paper_timeout: float = 300

    @property
    def capacity(self) -> int:
        return max(1, min(self.max_concurrency, 16)) if self.parallel else 1

    @classmethod
    def from_env(cls) -> DispatchLimits:
        return cls(
            parallel=flag("ALLOW_PARALLEL_FULL_CYCLES"),
            max_concurrency=int(seconds("MAX_CONCURRENT_DISPATCHES", 1, 1, 16)),
            run_timeout=seconds("RUN_ONCE_TIMEOUT_SEC", 1800, 60, 7200),
            paper_timeout=seconds("PAPER_TRADING_CYCLE_TIMEOUT_SEC", 300, 1),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderCapacity:
    enabled: bool = False
    concurrency: int | None = None
    bulk_external: bool = False

    @classmethod
    def for_gateway(cls, gateway: Any, health: dict[str, Any]) -> ProviderCapacity:
        provider = external_provider(gateway)
        if provider is None or health.get("scheduler_should_disable"):
            return cls()
        try:
            enabled = getattr(provider, "is_enabled", None)
            if callable(enabled) and not enabled():
                return cls()
        except Exception:
            return cls()
        try:
            limit = int(getattr(getattr(provider, "config", None), "max_concurrency", 0) or 0)
        except (ValueError, TypeError):
            limit = 0
        service = getattr(getattr(gateway, "raw", gateway), "generation_service", None)
        resolver = getattr(service, "_bulk_llm_enabled", None)
        bulk_external = flag("BULK_LLM_ENABLED", "BULK_STOCK_MATRIX_LLM_ENABLED")
        if callable(resolver):
            try:
                bulk_external = bool(resolver())
            except Exception:
                pass
        return cls(enabled=True, concurrency=limit if limit > 0 else None, bulk_external=bulk_external)


def external_provider(gateway: Any) -> Any:
    target = getattr(gateway, "raw", gateway)
    service = getattr(target, "generation_service", None)
    generator = getattr(service, "llm_generator", None) or getattr(target, "llm_generator", None)
    return getattr(generator, "external_provider", None)


def provider_health(gateway: Any) -> dict[str, Any]:
    getter = getattr(external_provider(gateway), "get_health_snapshot", None)
    if not callable(getter):
        return {}
    try:
        return dict(getter() or {})
    except Exception:
        return {}


@dataclass(frozen=True, slots=True, kw_only=True)
class ResearchLimits:
    scan_tasks: int = defaults.AUTONOMY_MAX_RESEARCH_TASKS
    bulk_tasks: int = defaults.AUTONOMY_MAX_BULK_RESEARCH_TASKS
    reserved_bulk_tasks: int = defaults.AUTONOMY_RESERVED_BULK_RESEARCH_TASKS
    candidates_per_task: int = defaults.AUTONOMY_CANDIDATES_PER_TASK
    task_hard_cap: int = defaults.AUTONOMY_TASK_HARD_CAP
    concurrency: int = defaults.RESEARCH_TASK_CONCURRENCY
    bulk_concurrency: int = defaults.STOCK_STRATEGY_MATRIX_BULK_CONCURRENCY
    task_timeout: float = 180
    external_timeout: float = 120
    bulk_timeout: float = 360
    fallback_timeout: float = 10

    @classmethod
    def from_env(cls) -> ResearchLimits:
        return cls(
            task_timeout=seconds("RESEARCH_TASK_TIMEOUT_SEC", 180, 15, 1800),
            external_timeout=seconds("EXTERNAL_RESEARCH_TASK_TIMEOUT_SEC", 120, 0.001, 600),
            bulk_timeout=seconds("BULK_RESEARCH_TASK_TIMEOUT_SEC", 360, 60, 1800),
            fallback_timeout=seconds("LOCAL_FALLBACK_TASK_TIMEOUT_SEC", 10, 0.001, 120),
        )

    def lanes(self, provider: ProviderCapacity, *, has_bulk_tasks: bool) -> tuple[int, int]:
        standard = self.concurrency
        if has_bulk_tasks and provider.bulk_external:
            standard = max(standard, self.bulk_concurrency)
        if provider.enabled and provider.concurrency is not None:
            standard = min(standard, provider.concurrency)
        standard = max(1, standard)
        bulk = max(1, self.bulk_concurrency) if has_bulk_tasks and not provider.bulk_external else standard
        return standard, bulk

    def timeout(
        self,
        provider: ProviderCapacity,
        task: dict[str, Any] | None,
        *,
        local_fallback: bool = False,
        base_timeout: float | None = None,
    ) -> float:
        payload = task or {}
        source = str(payload.get("task_source") or "").strip().lower()
        task_id = str(payload.get("task_id") or payload.get("task_key") or "").strip().lower()
        opportunity = str(payload.get("opportunity_type") or "").strip().lower()
        bulk = (
            source in {"bulk_stock_matrix", "stock_strategy_matrix", "matrix"}
            or "bulk_matrix" in task_id
            or "bulk_stock_matrix" in task_id
            or opportunity in {"bulk_stock_matrix", "stock_strategy_matrix"}
        )
        timeout = self.task_timeout if base_timeout is None else base_timeout
        cap = self.external_timeout
        if bulk:
            timeout, cap = max(timeout, self.bulk_timeout), max(cap, self.bulk_timeout)
        if provider.enabled and not payload.get("disable_external_llm"):
            if source != "bulk_stock_matrix" or provider.bulk_external:
                timeout = min(timeout, cap)
        return min(timeout, self.fallback_timeout) if local_fallback else timeout

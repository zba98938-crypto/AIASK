"""Bind cycle stages without passing a scheduler or a runtime registry."""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any

from ...contracts.dependencies import RuntimeProviders
from ...domain.constants import (
    FACTORY_STARTUP_WARMUP_ENABLED,
    FACTORY_STARTUP_WARMUP_TASK_TYPE,
    FACTORY_STARTUP_WARMUP_FORCE,
    FACTORY_STARTUP_WARMUP_LIMIT,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class CycleFactories:
    """Create stage-specific services using the current host's explicitly bound capabilities."""

    providers: RuntimeProviders
    vector_gateway: Any = None
    validation_gateway: Any = None
    risk_gateway: Any = None
    incubation_gateway: Any = None

    @staticmethod
    def _construct(factory: Any, kwargs: dict[str, Any]) -> Any:
        # Determine supported optional injection points *before* constructing a service.
        try:
            parameters = inspect.signature(factory).parameters
        except (TypeError, ValueError):
            return factory(**kwargs)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
            return factory(**kwargs)
        allowed = {
            key
            for key, param in parameters.items()
            if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        return factory(**{key: value for key, value in kwargs.items() if key in allowed})

    def collector(self, factory_pkg):
        sentiment = self.providers.sentiment_analyzer
        kwargs = {"index_kline_provider": self.providers.index_kline_provider}
        if sentiment is not None:
            kwargs["sentiment_analyzer_factory"] = lambda: sentiment
        return self._construct(factory_pkg.DataCollector, kwargs)

    def deduplicator(self, factory_pkg):
        deduplicator_cls = factory_pkg.Deduplicator
        kwargs = {}
        if self.vector_gateway is not None:
            kwargs["vector_gateway"] = self.vector_gateway
        return self._construct(deduplicator_cls, kwargs)

    def submitter(self, factory_pkg):
        submitter_cls = factory_pkg.StrategySubmitter
        kwargs = {"providers": self.providers}
        if self.validation_gateway is not None:
            kwargs["validation_gateway"] = self.validation_gateway
        if self.risk_gateway is not None:
            kwargs["risk_gateway"] = self.risk_gateway
        if self.incubation_gateway is not None:
            kwargs["incubation_gateway"] = self.incubation_gateway
        return self._construct(submitter_cls, kwargs)

    async def warmup(self) -> dict[str, Any]:
        if not FACTORY_STARTUP_WARMUP_ENABLED:
            return {
                "ok": True,
                "status": "disabled",
                "task_type": FACTORY_STARTUP_WARMUP_TASK_TYPE,
                "force": FACTORY_STARTUP_WARMUP_FORCE,
                "matched": 0,
                "executed": 0,
                "failed": 0,
                "executed_task_ids": [],
                "failed_schedule_ids": [],
                "schedules": [],
            }

        runner = self.providers.runtime_warmup_runner
        if runner is None:
            raise RuntimeError(
                "strategy-factory requires runtime providers for full cycle execution; missing_provider=runtime_warmup_runner"
            )
        try:
            result = runner(
                task_type=FACTORY_STARTUP_WARMUP_TASK_TYPE,
                force=FACTORY_STARTUP_WARMUP_FORCE,
                limit=FACTORY_STARTUP_WARMUP_LIMIT,
                source="strategy_factory",
            )
            return await result if inspect.isawaitable(result) else result
        except Exception as exc:
            return {
                "ok": False,
                "status": "failed",
                "task_type": FACTORY_STARTUP_WARMUP_TASK_TYPE,
                "force": FACTORY_STARTUP_WARMUP_FORCE,
                "matched": 0,
                "executed": 0,
                "failed": 0,
                "executed_task_ids": [],
                "failed_schedule_ids": [],
                "schedules": [],
                "error": str(exc),
            }

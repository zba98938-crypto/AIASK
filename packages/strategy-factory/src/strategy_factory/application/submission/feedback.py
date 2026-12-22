"""Report realized factor performance after the lifecycle decision."""

from __future__ import annotations

import logging
from typing import Any, Optional

from ...contracts.dependencies import RuntimeProviders
from ...contracts.factory import FactorPoolGateway

logger = logging.getLogger(__name__)


class FactorFeedback:
    def __init__(self, *, providers: RuntimeProviders, gateway: FactorPoolGateway | None = None):
        self.providers = providers
        self._gateway = gateway

    def gateway(self) -> FactorPoolGateway:
        if self._gateway is None:
            factory = self.providers.factor_pool_gateway
            if factory is None or (gateway := factory()) is None:
                raise RuntimeError("missing_provider=factor_pool_gateway")
            self._gateway = gateway
        return self._gateway

    @staticmethod
    def _factor_feedback_float(value, default: float = 0.0) -> float:
        try:
            if value is None:
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _factor_pool_factor_id_from_candidate(cls, candidate: dict) -> str:
        payload = dict(candidate or {})
        params = dict(payload.get("params") or {})
        metadata = dict(payload.get("metadata") or {})
        factor_meta = dict(payload.get("factor_pool_metadata") or {})
        return str(
            metadata.get("factor_pool_factor_id")
            or payload.get("factor_pool_factor_id")
            or params.get("factor_pool_factor_id")
            or factor_meta.get("factor_id")
            or ""
        ).strip()

    @classmethod
    def _factor_feedback_realized_ic(
        cls,
        metrics: dict,
        validation_report: Optional[dict],
    ) -> float:
        metric_payload = dict(metrics or {})
        for key in ("ic_mean", "rank_ic_mean", "mean_ic", "oos_rank_ic_mean"):
            if metric_payload.get(key) is not None:
                return cls._factor_feedback_float(metric_payload.get(key))
        for bucket_name in ("factor_metrics", "statistical_validation", "validation"):
            bucket = dict(metric_payload.get(bucket_name) or {})
            for key in ("ic_mean", "rank_ic_mean", "oos_rank_ic_mean"):
                if bucket.get(key) is not None:
                    return cls._factor_feedback_float(bucket.get(key))

        report = dict(validation_report or {})
        for bucket_name in ("walk_forward", "oos_validation", "metrics"):
            bucket = dict(report.get(bucket_name) or {})
            for key in ("oos_rank_ic_mean", "rank_ic_mean", "ic_mean"):
                if bucket.get(key) is not None:
                    return cls._factor_feedback_float(bucket.get(key))
        return 0.0

    async def report(
        self,
        *,
        candidate: dict,
        strategy_id: str,
        metrics: dict,
        validation_report: Optional[dict],
        gate: dict,
        read_only: bool,
    ) -> dict[str, Any]:
        factor_id = self._factor_pool_factor_id_from_candidate(candidate)
        if read_only:
            return {"reported": False, "reason": "read_only"}
        if not factor_id:
            return {"reported": False, "reason": "missing_factor_pool_factor_id"}
        if not bool((gate or {}).get("passed")):
            return {"reported": False, "reason": "gate_not_passed", "factor_id": factor_id}

        payload = {
            "realized_ic": self._factor_feedback_realized_ic(metrics, validation_report),
            "realized_turnover": self._factor_feedback_float(
                (metrics or {}).get("turnover_rate") or (metrics or {}).get("turnover")
            ),
            "realized_cost": self._factor_feedback_float(
                (metrics or {}).get("estimated_cost_rate")
                or dict((metrics or {}).get("cost_assumptions") or {}).get("commission_rate")
            ),
            "period": "submission",
        }
        try:
            await self.gateway().report_factor_performance(
                factor_id,
                strategy_id,
                payload,
            )
            return {"reported": True, "factor_id": factor_id, "metrics": payload}
        except Exception as exc:
            logger.debug(
                "StrategySubmitter: factor performance report failed for %s/%s: %s",
                factor_id,
                strategy_id,
                exc,
            )
            return {
                "reported": False,
                "factor_id": factor_id,
                "reason": "report_failed",
                "error": str(exc),
            }

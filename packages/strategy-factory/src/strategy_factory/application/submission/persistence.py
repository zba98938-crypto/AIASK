"""Candidate, trade prediction, metric and final quality report persistence."""

from __future__ import annotations

import inspect
import logging
from typing import Any, Callable, Optional

from ...contracts.run_context import status_metadata
from ...contracts.submission import SubmissionExecutionOptions
from ...infrastructure.factory_repository import FactoryRepository
from .. import utils
from .._runtime_toggles import diagnostic_observation_final_status
from .repository import optional_method

logger = logging.getLogger(__name__)


class StrategyUpsertService:
    """Persist one strategy, its predictions and metrics on the same connection."""

    def __init__(self, *, update_status: Callable | None = None):
        self.update_status = update_status if update_status is not None else utils._update_strategy_status
        self._failures: list[dict] = []

    def drain_failures(self) -> list[dict]:
        items, self._failures = self._failures, []
        return items

    def recover_failures(self, batch: StrategyUpsertService) -> None:
        """Collect pending writes from a completed batch exactly once."""
        self._failures.extend(batch.drain_failures())

    async def persist_candidate(
        self,
        *,
        strategy_id: str,
        candidate: dict[str, Any],
        data: dict[str, Any],
        metrics: dict[str, Any],
        validation_report: Optional[dict[str, Any]],
        risk_report: Optional[dict[str, Any]],
        gate: dict[str, Any],
        repository: FactoryRepository,
        refresh_existing: bool,
        read_only: bool,
        source: str = "strategy_factory_submit",
    ) -> bool:
        if read_only:
            return True
        db = repository.connection
        initial_status = None
        if not refresh_existing:
            is_diagnostic_observation = bool(candidate.get("diagnostic_observation"))
            initial_status = diagnostic_observation_final_status() if is_diagnostic_observation else "submitted"
            data = {**dict(data or {}), "status": initial_status}
            run_id = candidate.get("factory_run_id") or (data.get("params") or {}).get("factory_run_id")
            provenance = status_metadata({"factory_run_id": run_id} if run_id else {})
            if provenance:
                data["_factory_initial_run_id"] = provenance["factory_run_id"]
        await repository.call("save_strategy", data)
        await self._persist_trade_prediction(
            strategy_id=strategy_id,
            candidate=candidate,
            data=data,
            gate=gate,
            db=db,
            source=source,
        )
        await self.persist_metrics(strategy_id, metrics, validation_report, risk_report, db)
        if not refresh_existing:
            strategy_explanation = dict(
                (data.get("params") or {}).get("strategy_explanation")
                or candidate.get("strategy_explanation")
                or {}
            )
            await self.update_status(
                db,
                strategy_id,
                initial_status,
                actor_id="strategy_factory",
                reason=(
                    "factory_submit_diagnostic_observation" if is_diagnostic_observation else "factory_submit"
                ),
                metadata={
                    **provenance,
                    "spawn_reason": candidate.get("spawn_reason"),
                    "strategy_explanation": strategy_explanation,
                    "strategy_explanation_summary": strategy_explanation.get("summary"),
                    "strategy_explanation_labels": list(strategy_explanation.get("labels") or []),
                    "dedup_result": candidate.get("dedup_result") or {},
                    "incubation_budget": dict(candidate.get("incubation_budget") or {}),
                    "diagnostic_observation": bool(candidate.get("diagnostic_observation")),
                    "diagnostic_fingerprint": candidate.get("diagnostic_fingerprint"),
                    "diagnostic_reason": candidate.get("diagnostic_reason"),
                },
            )
        return True

    async def _persist_trade_prediction(
        self,
        *,
        strategy_id: str,
        candidate: dict[str, Any],
        data: dict[str, Any],
        gate: dict[str, Any],
        db: Any,
        source: str,
    ) -> bool:
        params = dict((data or {}).get("params") or {})
        contract = dict(
            params.get("trade_prediction_contract") or (candidate or {}).get("trade_prediction_contract") or {}
        )
        status = (
            str(
                params.get("trade_prediction_contract_status")
                or (candidate or {}).get("trade_prediction_contract_status")
                or ""
            )
            .strip()
            .lower()
        )
        contract_hash = str(
            params.get("trade_prediction_contract_hash")
            or contract.get("contract_hash")
            or (candidate or {}).get("trade_prediction_contract_hash")
            or ""
        ).strip()
        if status != "ready" or not contract or not contract_hash:
            return False
        save_method = optional_method(db, "save_strategy_trade_prediction")
        if save_method is None:
            return False
        contract = {
            **contract,
            "strategy_id": strategy_id,
            "contract_hash": contract_hash,
        }
        prediction_id = str(
            params.get("trade_prediction_id")
            or contract.get("prediction_id")
            or f"tp_{strategy_id}_{contract_hash[:16]}"
        ).strip()
        payload = {
            "prediction_id": prediction_id,
            "strategy_id": strategy_id,
            "stock_code": contract.get("stock_code"),
            "prediction_as_of": contract.get("prediction_as_of"),
            "target_trading_date": contract.get("target_trading_date"),
            "direction": contract.get("direction"),
            "confidence": contract.get("confidence"),
            "horizon": contract.get("horizon"),
            "contract_version": contract.get("contract_version"),
            "contract_source": contract.get("contract_source"),
            "contract_hash": contract_hash,
            "contract_json": contract,
            "prediction_status": "pending",
            "metadata": {
                "source": source or "strategy_factory_submit",
                "candidate_id": (candidate or {}).get("id") or (candidate or {}).get("candidate_id"),
                "submission_lane": (gate or {}).get("submission_lane"),
                "trade_prediction_contract_status": status,
            },
        }
        try:
            result = save_method(payload)
            if inspect.isawaitable(result):
                await result
            return True
        except Exception as exc:
            self._failures.append(
                {
                    "strategy_id": strategy_id,
                    "period": "trade_prediction",
                    "payload": payload,
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                    "attempts": 1,
                }
            )
            return False

    async def save_metric_with_retry(
        self,
        db,
        strategy_id: str,
        period: str,
        payload: dict,
        *,
        attempts: int = 3,
        initial_delay: float = 0.2,
    ) -> bool:
        """指标写入失败时按指数退避重试。

        最多 ``attempts`` 次（首次立即尝试，默认延迟 0.2s 和 0.5s 重试），全部失败后
        将 (strategy_id, period, payload, last_error) 记入实例 DLQ 列表
        ``_failures``，供 cycle runner / 监控读取。
        """
        delays = [0.0]
        delay = initial_delay
        for _ in range(max(attempts - 1, 0)):
            delays.append(delay)
            delay = min(delay * 2.5, 1.5)
        import asyncio as _asyncio_local

        last_exc: Optional[Exception] = None
        for delay in delays:
            if delay > 0:
                await _asyncio_local.sleep(delay)
            try:
                await db.save_strategy_metrics(strategy_id, period, payload)
                return True
            except Exception as exc:
                last_exc = exc
                logger.debug(
                    "StrategySubmitter: save %s metrics attempt failed for %s (delay=%.1fs): %s",
                    period,
                    strategy_id,
                    delay,
                    exc,
                )
        logger.warning(
            "StrategySubmitter: save %s metrics failed for %s after %d attempts: %s",
            period,
            strategy_id,
            len(delays),
            last_exc,
        )
        self._failures.append(
            {
                "strategy_id": strategy_id,
                "period": period,
                "payload": payload,
                "error": str(last_exc) if last_exc else None,
                "error_type": type(last_exc).__name__ if last_exc else None,
                "attempts": len(delays),
            }
        )
        return False

    async def persist_metrics(
        self,
        strategy_id: str,
        metrics: dict,
        validation_report: Optional[dict],
        risk_report: Optional[dict],
        db,
    ) -> None:
        """Gate-3 决策后再落库指标，避免未通过候选提前写入。"""
        if metrics:
            await self.save_metric_with_retry(
                db,
                strategy_id,
                "backtest",
                {
                    "sharpe_ratio": metrics.get("sharpe_ratio"),
                    "total_return": metrics.get("total_return"),
                    "max_drawdown": metrics.get("max_drawdown"),
                    "win_rate": metrics.get("win_rate"),
                    "trade_count": int(metrics.get("trades_count", 0)),
                },
            )

        if validation_report:
            rating = validation_report.get("rating", {})
            await self.save_metric_with_retry(
                db,
                strategy_id,
                "validation",
                {
                    "grade": rating.get("grade"),
                    "total_score": rating.get("total_score"),
                    "oos_rank_ic": validation_report.get("walk_forward", {}).get("oos_rank_ic_mean"),
                    "recommendation": rating.get("recommendation"),
                },
            )

        if risk_report:
            await self.save_metric_with_retry(db, strategy_id, "risk", risk_report)

    async def save_quality_report(
        self,
        db,
        strategy_id: str,
        quality_report: dict[str, Any],
        *,
        options: SubmissionExecutionOptions,
    ) -> None:
        if options.read_only or options.record_only:
            return
        save = optional_method(db, "save_strategy_quality_report")
        if save is not None:
            await save(strategy_id, "submission", quality_report)

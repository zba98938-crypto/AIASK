"""把信号跟踪器已经保存的交易日信号同步到孵化纸上账户。"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Optional

from strategy_factory.api.incubation import IncubationWriteCount

logger = logging.getLogger(__name__)


class SignalGenerator:
    """保留原有生成接口，避免再次编译策略或重复写入信号。"""

    async def generate(
        self,
        db: Any,
        strategy: dict[str, Any],
        *,
        signal_date: Optional[date] = None,
    ) -> dict[str, Any]:
        """同步指定交易日的已有信号，诊断队列只参与研究验证。"""
        sid = str(strategy.get("id") or "").strip()
        if not sid:
            return self._empty_result(sid)

        # Unspecified date → newest synced session, never the wall clock
        # (a Saturday run once wrote 1,921 signals dated a non-session).
        if signal_date is None:
            from .session_date import session_date_or_today

            signal_date = await session_date_or_today(db)
        today = signal_date

        if strategy.get("_intake_stage") == "diagnostic":
            return {
                "strategy_id": sid, "signal_date": str(today),
                "status": "skipped", "reason": "diagnostic_observation_only",
                "signals_generated": 0, "orders_created": 0, "errors": [],
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }

        try:
            from ..incubation import get_strategy_incubation_service

            incubation_service = get_strategy_incubation_service()
            sync_result = await incubation_service.sync_signals_to_orders(
                db, strategy, today
            )

            signals = IncubationWriteCount()
            orders = IncubationWriteCount()
            signals.add(sync_result, "signals_generated", "signal_generation")
            orders.add(sync_result, "orders_created", "order_sync", fallback="created_count")
            if "signals_generated" not in sync_result:
                signals.unknown("signal_count_not_reported")
            if "orders_created" not in sync_result and "created_count" not in sync_result:
                orders.unknown("order_count_not_reported")
            errors = list(sync_result.get("errors") or [])

            result = {
                "strategy_id": sid,
                "signal_date": str(today),
                **signals.fields("signals_generated"),
                **orders.fields("orders_created"),
                "errors": errors,
                "sync_result": sync_result,
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }

            if sync_result.get("success") is False or sync_result.get("status") in {"failed", "partial", "error"} or errors or sync_result.get("error"):
                result["status"] = "partial" if sync_result.get("status") == "partial" else "failed"
                result["error"] = str(sync_result.get("error") or sync_result.get("reason") or errors or result["status"])

            if signals.confirmed > 0:
                logger.debug(
                    "SignalGenerator: %s generated %d signals, %s orders on %s",
                    sid, signals.confirmed, orders.value, today,
                )

            return result

        except Exception as exc:
            logger.warning(
                "SignalGenerator: failed for %s on %s: %s", sid, today, exc
            )
            return {
                "strategy_id": sid,
                "signal_date": str(today),
                "status": "failed",
                "error": str(exc) or type(exc).__name__,
                "signals_generated": None,
                "signals_generated_reason": "signal_generation_partial_writes_unknown",
                "orders_created": None,
                "orders_created_reason": "order_sync_partial_writes_unknown",
                "errors": [str(exc)],
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }

    async def generate_batch(
        self,
        db: Any,
        strategies: list[dict[str, Any]],
        *,
        signal_date: Optional[date] = None,
    ) -> dict[str, Any]:
        """
        批量为策略生成信号。

        Args:
            db: 数据库连接
            strategies: 策略列表
            signal_date: 信号日期

        Returns:
            批量生成结果摘要
        """
        if signal_date is None:
            from .session_date import session_date_or_today

            signal_date = await session_date_or_today(db)
        today = signal_date
        total_signals = IncubationWriteCount()
        total_orders = IncubationWriteCount()
        generated_count = IncubationWriteCount()
        error_count = 0
        results: dict[str, dict[str, Any]] = {}

        for strategy in strategies:
            sid = str(strategy.get("id") or "").strip()
            if not sid or sid in results:
                continue

            result = await self.generate(db, strategy, signal_date=today)
            results[sid] = result

            total_signals.add(result, "signals_generated", "signal_generation")
            total_orders.add(result, "orders_created", "order_sync")
            if result.get("signals_generated") is None:
                generated_count.unknown(result.get("signals_generated_reason") or "signal_count_not_reported")
            elif int(result["signals_generated"]) > 0:
                generated_count.confirmed += 1
            if result.get("errors") or result.get("error"):
                error_count += 1

        return {
            "signal_date": str(today),
            "total_strategies": len(strategies),
            **generated_count.fields("generated_count"),
            "error_count": error_count,
            **total_signals.fields("total_signals"),
            **total_orders.fields("total_orders"),
            "results": results,
        }

    def _empty_result(self, strategy_id: str) -> dict[str, Any]:
        return {
            "strategy_id": strategy_id,
            "signal_date": str(date.today()),
            "signals_generated": 0,
            "orders_created": 0,
            "errors": ["invalid strategy_id"],
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

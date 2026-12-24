"""Off-hours event, theme and outbox maintenance."""

from __future__ import annotations

from contextlib import suppress
import logging
import os
from datetime import datetime
from typing import Any, Optional

logger = logging.getLogger(__name__)


class EventMaintenance:
    """Track off-hours maintenance intervals independently of factory-run counters."""

    def __init__(self) -> None:
        self._last_theme_seed_at = None
        self._last_theme_exposure_refresh_at = None
        self._last_theme_regression_run_at = None
        self._last_event_outbox_drain_at = None
        self._last_event_theme_maintenance_result = None

    @staticmethod
    def _maintenance_env_bool(name: str, default: bool = False) -> bool:
        raw = str(os.getenv(name) or "").strip().lower()
        return raw in ("1", "true", "yes", "on") if raw else default

    @staticmethod
    def _maintenance_seconds(name: str, default: int) -> int:
        try:
            return max(1, int(os.getenv(name, str(default)) or default))
        except Exception:
            return max(1, int(default))

    @staticmethod
    def _maintenance_due(last_at: Optional[datetime], now: datetime, interval_seconds: int) -> bool:
        if last_at is None:
            return True
        return (now - last_at).total_seconds() >= float(interval_seconds)

    async def _drain_event_outbox_maintenance(self, db, *, limit: int) -> dict[str, Any]:
        from ..research.event_task_generator import generate_tasks_from_active_events

        generated = await generate_tasks_from_active_events(
            db,
            force_enabled=True,
            persist_lineage=False,
            event_limit=max(1, limit),
        )
        tasks = list(generated.get("tasks") or [])
        lineage_records = list(generated.get("lineage_records") or [])
        lineage_by_key = {
            str(item.get("dedupe_key") or "").strip(): dict(item or {})
            for item in lineage_records
            if str(item.get("dedupe_key") or "").strip()
        }
        processed = 0
        skipped = 0
        failed = 0
        for task in tasks[: max(1, limit)]:
            context = dict(task.get("event_context") or {})
            dedupe_key = str(context.get("dedupe_key") or "").strip()
            record = lineage_by_key.get(dedupe_key)
            if not dedupe_key or not record:
                skipped += 1
                continue
            try:
                claim = await db.claim_event_outbox(
                    {
                        "dedupe_key": dedupe_key,
                        "source_event_id": record.get("event_id") or context.get("event_id"),
                        "theme_code": record.get("theme_code") or task.get("candidate_family"),
                        "event_type": context.get("event_type") or task.get("opportunity_type"),
                    }
                )
                if not claim.get("claimed"):
                    skipped += 1
                    continue
                await db.upsert_event_task_lineage(record)
                await db.mark_event_outbox_processed(dedupe_key)
                processed += 1
            except Exception as exc:
                failed += 1
                with suppress(Exception):
                    await db.mark_event_outbox_failed(dedupe_key, error=str(exc))
        return {
            "status": "completed",
            "generated_task_count": len(tasks),
            "candidate_lineage_count": len(lineage_records),
            "processed": processed,
            "skipped": skipped,
            "failed": failed,
        }

    async def run(self, db, *, now: datetime, market_hours: bool) -> dict[str, Any]:
        if market_hours:
            return {"status": "skipped", "reason": "market_hours"}

        seed_enabled = self._maintenance_env_bool(
            "STRATEGY_FACTORY_THEME_SEED_AUTO_ENABLED",
            True,
        )
        exposure_enabled = self._maintenance_env_bool(
            "STRATEGY_FACTORY_THEME_EXPOSURE_AUTO_REFRESH_ENABLED",
            True,
        )
        outbox_enabled = self._maintenance_env_bool(
            "STRATEGY_FACTORY_EVENT_OUTBOX_AUTO_DRAIN_ENABLED",
            True,
        )
        regression_enabled = self._maintenance_env_bool(
            "STRATEGY_FACTORY_THEME_REGRESSION_AUTO_RUN_ENABLED",
            True,
        )
        if not (seed_enabled or exposure_enabled or outbox_enabled or regression_enabled):
            return {"status": "disabled"}

        resolved_db = db
        results: dict[str, Any] = {
            "status": "completed",
            "ran": [],
            "skipped": [],
            "errors": [],
        }

        if seed_enabled:
            interval = self._maintenance_seconds(
                "STRATEGY_FACTORY_THEME_SEED_INTERVAL_SEC",
                86400,
            )
            if self._maintenance_due(getattr(self, "_last_theme_seed_at", None), now, interval):
                try:
                    from ..research.theme_seed import seed_default_theme_graph

                    results["theme_seed"] = await seed_default_theme_graph(
                        resolved_db,
                        overwrite=False,
                        updated_by="scheduler",
                    )
                    self._last_theme_seed_at = now
                    results["ran"].append("theme_seed")
                except Exception as exc:
                    results["errors"].append({"step": "theme_seed", "error": str(exc)})
            else:
                results["skipped"].append("theme_seed_not_due")

        if exposure_enabled:
            interval = self._maintenance_seconds(
                "STRATEGY_FACTORY_THEME_EXPOSURE_REFRESH_INTERVAL_SEC",
                86400,
            )
            if self._maintenance_due(getattr(self, "_last_theme_exposure_refresh_at", None), now, interval):
                try:
                    from ..research.theme_exposure_builder import ThemeExposureBuilder

                    batch_size = max(
                        1, min(int(os.getenv("STRATEGY_FACTORY_THEME_EXPOSURE_BATCH_SIZE", "1000") or 1000), 10000)
                    )
                    results["theme_exposure_refresh"] = await ThemeExposureBuilder(
                        batch_size=batch_size,
                    ).build(resolved_db, batch_size=batch_size)
                    self._last_theme_exposure_refresh_at = now
                    results["ran"].append("theme_exposure_refresh")
                except Exception as exc:
                    results["errors"].append({"step": "theme_exposure_refresh", "error": str(exc)})
            else:
                results["skipped"].append("theme_exposure_refresh_not_due")

        if outbox_enabled:
            interval = self._maintenance_seconds(
                "STRATEGY_FACTORY_EVENT_OUTBOX_DRAIN_INTERVAL_SEC",
                1800,
            )
            if self._maintenance_due(getattr(self, "_last_event_outbox_drain_at", None), now, interval):
                try:
                    limit = max(1, min(int(os.getenv("STRATEGY_FACTORY_EVENT_OUTBOX_DRAIN_LIMIT", "10") or 10), 100))
                    results["outbox_drain"] = await self._drain_event_outbox_maintenance(resolved_db, limit=limit)
                    self._last_event_outbox_drain_at = now
                    results["ran"].append("outbox_drain")
                except Exception as exc:
                    results["errors"].append({"step": "outbox_drain", "error": str(exc)})
            else:
                results["skipped"].append("outbox_drain_not_due")

        if regression_enabled:
            interval = self._maintenance_seconds(
                "STRATEGY_FACTORY_THEME_REGRESSION_INTERVAL_SEC",
                604800,
            )
            if self._maintenance_due(getattr(self, "_last_theme_regression_run_at", None), now, interval):
                try:
                    from ..research.theme_response_regression import ThemeResponseRegression

                    results["theme_regression_run"] = await ThemeResponseRegression().run_full_update(resolved_db)
                    self._last_theme_regression_run_at = now
                    results["ran"].append("theme_regression_run")
                except Exception as exc:
                    results["errors"].append({"step": "theme_regression_run", "error": str(exc)})
            else:
                results["skipped"].append("theme_regression_not_due")

        if results["errors"]:
            results["status"] = "partial"
        self._last_event_theme_maintenance_result = results
        return results

"""Durable cursor, cycle budget, family feedback and circuit state for one scheduler."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from .._bulk_cursor import extract_bulk_stock_cursor, resolve_bulk_stock_matrix_cursor
from .feedback import update_scheduler_family_gate_feedback
from .policy import seconds
from .receipts import has_negative_flag, require_write

logger = logging.getLogger(__name__)

_BUDGET_FIELDS = (
    "combined_research_task_budget",
    "scan_research_task_budget",
    "reserved_bulk_task_budget",
    "selected_scan_task_count",
    "selected_bulk_task_count",
    "planned_bulk_task_count",
    "clipped_bulk_task_count",
    "bulk_stock_matrix_effective_task_budget",
    "incubation_budget_family_counts",
)


class CheckpointUnavailable(RuntimeError):
    """The scheduler cannot start a cycle until its checkpoint can be read."""


def _count(value: Any, fallback: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return fallback


def _submitted(budget: dict[str, Any]) -> float | None:
    counts = budget.get("incubation_budget_family_counts")
    if not isinstance(counts, dict) or not counts:
        return None
    values = [_count(v, -1) for v in counts.values()]
    return None if -1 in values else float(sum(values))


def _cursor_snapshot(result: dict[str, Any]) -> dict[str, Any] | None:
    """A failed plan cannot reset the last usable offset to a synthetic zero."""
    if result.get("status") in {"failed", "interrupted", "running", "skipped"}:
        return None
    summary = result.get("summary") or {}
    if not summary.get("bulk_stock_matrix_enabled") or summary.get("bulk_stock_matrix_skip_reason"):
        return None
    keys = ("bulk_stock_matrix_next_task_offset", "bulk_stock_matrix_next_universe_offset")
    provided = [summary[key] for key in keys if key in summary]
    if not provided or any(_count(value, -1) < 0 for value in provided):
        return None
    return {
        "run_id": result.get("run_id"),
        "summary": {
            key: value
            for key, value in summary.items()
            if key.startswith("bulk_stock_matrix_") and isinstance(value, (int, bool, str)) and "error" not in key
        },
    }


@dataclass(frozen=True, slots=True)
class FeedbackPolicy:
    alpha: float = 0.3
    ema_floor: float = 0.15
    reset_interval: int = 20

    @classmethod
    def from_env(cls) -> FeedbackPolicy:
        return cls(
            ema_floor=seconds("EMA_FLOOR", 0.15),
            reset_interval=int(seconds("EMA_EXPLORATION_RESET_INTERVAL", 20)),
        )


@dataclass(slots=True)
class SchedulerState:
    cycle_count: int = 0
    daily_run_date: str | None = None
    daily_run_count: int = 0
    consecutive_failures: int = 0
    circuit_state: str = "closed"
    circuit_backoff: float = 1800
    circuit_open_until: datetime | None = None
    family_gate_feedback: dict[str, dict[str, Any]] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    feedback: FeedbackPolicy = field(default_factory=FeedbackPolicy.from_env)
    _cursor: dict[str, Any] | None = None
    _restored: bool = False
    _restore_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _restored_cursor: bool = False

    @property
    def recent_submissions(self) -> float | None:
        return _submitted(self.budget)

    @property
    def cursor(self) -> dict[str, Any]:
        result = self._cursor or {}
        source = "persisted_run" if self._restored_cursor else "last_result"
        return extract_bulk_stock_cursor(
            result.get("summary"),
            source=source if result else "default",
            run_id=result.get("run_id"),
        )

    async def resolve_cursor(self, db: Any) -> dict[str, Any]:
        if self._cursor:
            return self.cursor
        return await resolve_bulk_stock_matrix_cursor(last_result=None, db=db, logger_=logger)

    def rollover(self, now: datetime) -> None:
        today = now.date().isoformat()
        if self.daily_run_date != today:
            self.daily_run_date = today
            self.daily_run_count = 0

    async def restore(self, db: Any, *, now: datetime) -> None:
        """Load before a timer or dispatch starts. Never rewind an active run."""
        async with self._restore_lock:
            if not self._restored:
                loader = getattr(db, "load_scheduler_state", None)
                if callable(loader):
                    try:
                        snapshot = loader()
                        if inspect.isawaitable(snapshot):
                            snapshot = await snapshot
                        if snapshot is not None:
                            self._validate_snapshot(snapshot)
                            if snapshot:
                                self._load(snapshot, now)
                    except NotImplementedError:
                        pass  # This optional provider has no checkpoint support.
                    except Exception as exc:
                        # The typed adapter can expose a method that its
                        # underlying optional provider does not implement.
                        if not isinstance(exc, AttributeError) or exc.name != "load_scheduler_state":
                            raise CheckpointUnavailable(f"Scheduler checkpoint unavailable: {exc}") from exc
                self._restored = True
            self.rollover(now)

    def _validate_snapshot(self, data: Any) -> None:
        # An absent checkpoint is normal on first use. An acknowledgement
        # without any checkpoint fields must never reset a live budget.
        if not isinstance(data, Mapping):
            raise ValueError("invalid scheduler checkpoint")
        if not data:
            return
        if (
            not data.keys() & self.snapshot().keys()
            or data.get("truncated")
            or data.get("storage_mode") in {"compact_json", "dropped_large_payload"}
            or data.get("error")
            or has_negative_flag(data)
            or str(data.get("status") or "").strip().lower() not in {"", "ok", "success"}
        ):
            raise ValueError("invalid or incomplete scheduler checkpoint")
        for key in ("cycle_count", "daily_run_count", "consecutive_failures"):
            if key in data:
                value = str(data[key]).strip()
                if not (value.isascii() and value.isdecimal()):
                    raise ValueError(f"invalid checkpoint counter: {key}")
        if "circuit_state" in data and str(data["circuit_state"]).lower() not in {"closed", "open", "half_open"}:
            raise ValueError("invalid checkpoint circuit state")

    def _load(self, data: Mapping[str, Any], now: datetime) -> None:
        self.cycle_count = _count(data.get("cycle_count"))
        self.daily_run_date = data.get("daily_run_date")
        self.daily_run_count = _count(data.get("daily_run_count"))
        self.consecutive_failures = _count(data.get("consecutive_failures"))
        mode = str(data.get("circuit_state") or "").lower()
        if mode in {"open", "closed", "half_open"}:
            self.circuit_state = mode
        if mode == "open":
            self.circuit_backoff = _count(data.get("circuit_backoff"), self.circuit_backoff)
            try:
                until = datetime.fromisoformat(str(data.get("circuit_open_until")))
                self.circuit_open_until = (
                    until.astimezone(now.tzinfo) if until.tzinfo else until.replace(tzinfo=now.tzinfo)
                )
            except ValueError:
                # Legacy snapshots stored only "open". Give them one bounded
                # cool-down, otherwise a restart would prevent any future probe.
                self.circuit_open_until = now + timedelta(seconds=self.circuit_backoff)
        feedback = data.get("family_gate_feedback")
        if isinstance(feedback, dict):
            self.family_gate_feedback = {
                str(key).strip(): deepcopy(item)
                for key, item in feedback.items()
                if str(key or "").strip() and isinstance(item, dict)
            }
        budget = data.get("budget")
        if isinstance(budget, dict):
            self.budget = {k: deepcopy(budget[k]) for k in _BUDGET_FIELDS if k in budget}
        cursor = data.get("bulk_stock_matrix_cursor")
        if isinstance(cursor, dict) and isinstance(cursor.get("summary"), dict):
            self._cursor = _cursor_snapshot(cursor)
            self._restored_cursor = bool(self._cursor)

    def stage_cycle(self, result: dict[str, Any]) -> SchedulerState:
        """Compute summary feedback without exposing an uncommitted cursor to other requests."""
        pending = replace(self, family_gate_feedback=deepcopy(self.family_gate_feedback), budget=deepcopy(self.budget))
        pending.record_cycle(result)
        return pending

    def publish_cycle(self, pending: SchedulerState) -> None:
        # Timer counters and circuit state have separate owners.
        self.cycle_count = pending.cycle_count
        self.family_gate_feedback = pending.family_gate_feedback
        self.budget = pending.budget
        self._cursor = pending._cursor
        self._restored_cursor = pending._restored_cursor

    def record_cycle(self, result: dict[str, Any]) -> None:
        """Capture one completed serial cycle. Parallel diagnostics never consume this cursor."""
        self.cycle_count += 1
        summary = dict(result.get("summary") or {})
        if cursor := _cursor_snapshot(result):
            self._cursor = cursor
            self._restored_cursor = False
        if result.get("status") not in {"failed", "interrupted", "skipped"}:
            self.budget.update({key: deepcopy(summary[key]) for key in _BUDGET_FIELDS if key in summary})
        try:
            self.family_gate_feedback, update = update_scheduler_family_gate_feedback(
                self.family_gate_feedback,
                result,
                cycle_count=self.cycle_count,
                alpha=self.feedback.alpha,
                ema_floor=self.feedback.ema_floor,
                exploration_reset_interval=self.feedback.reset_interval,
            )
        except Exception as exc:
            logger.warning("Family feedback unavailable for cycle %d: %s", self.cycle_count, exc)
            update = {}
        summary["scheduler_cycle_count"] = self.cycle_count
        if update:
            summary["family_gate_feedback_update"] = update
            for key in (
                "control_counts",
                "updated_family_count",
                "tracked_family_count",
                "active_families",
                "gate_3_input",
                "gate_3_passed",
                "gate_3_failed",
                "submitted",
                "gate_3_recorded",
                "created_audit_only",
            ):
                summary["family_gate_feedback_" + key] = update.get(key)
            summary["family_gate_feedback_failure_reason_topn"] = list(update.get("gate_3_failure_reason_topn") or [])
        result["summary"] = summary

    def snapshot(self) -> dict[str, Any]:
        return {
            "cycle_count": self.cycle_count,
            "daily_run_date": self.daily_run_date,
            "daily_run_count": self.daily_run_count,
            "consecutive_failures": self.consecutive_failures,
            "circuit_state": self.circuit_state,
            "circuit_backoff": self.circuit_backoff,
            "circuit_open_until": self.circuit_open_until.isoformat() if self.circuit_open_until else None,
            "family_gate_feedback": deepcopy(self.family_gate_feedback),
            "budget": deepcopy(self.budget),
            "bulk_stock_matrix_cursor": deepcopy(self._cursor),
        }

    async def persist(self, db: Any) -> bool:
        save = getattr(db, "save_scheduler_state", None)
        if not callable(save):
            return False
        if not self._restored and callable(getattr(db, "load_scheduler_state", None)):
            return False  # Never replace an unread checkpoint with startup defaults.
        async with self._write_lock:
            try:
                snapshot = self.snapshot()
                outcome = save(snapshot)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                identity = (
                    {"payload_json": snapshot}
                    if isinstance(outcome, Mapping) and "payload_json" in outcome
                    else snapshot
                )
                require_write("save_scheduler_state", outcome, identity=identity)
                return True
            except Exception as exc:
                logger.warning("Scheduler checkpoint not acknowledged: %s", exc)
                return False

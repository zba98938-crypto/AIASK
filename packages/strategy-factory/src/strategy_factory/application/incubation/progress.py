"""Cycle-local counters and cohort selection for the incubation orchestrator."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def failed(result: dict[str, Any], extra_statuses: set[str] | None = None) -> bool:
    return (
        result.get("success") is False
        or bool(result.get("error"))
        or str(result.get("status") or "").lower() in {"failed", "partial", "error", *(extra_statuses or ())}
    )


def select_cohorts(
    incubating: list[dict[str, Any]],
    paper: list[dict[str, Any]],
    diagnostic: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve one row per ID in incumbent, paper, then diagnostic order."""
    cohorts: dict[str, list[dict[str, Any]]] = {"incubating": [], "paper": [], "diagnostic": []}
    seen: set[str] = set()
    for stage, rows in zip(cohorts, (incubating, paper, diagnostic), strict=True):
        for row in rows:
            sid = str(row.get("id") or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            declared = str(row.get("_intake_stage") or stage)
            if stage == "diagnostic" or declared not in cohorts:
                declared = "diagnostic"
            elif stage == "paper" and declared == "incubating":
                declared = "paper"
            cohorts[declared].append({**row, "id": sid, "_intake_stage": declared})
    return cohorts["incubating"], cohorts["paper"], cohorts["diagnostic"]


@dataclass
class WriteCount:
    """Sum acknowledged deltas without treating a lost acknowledgement as zero."""

    confirmed: int = 0
    reason: str | None = None

    @property
    def value(self) -> int | None:
        return self.confirmed if self.reason is None else None

    def unknown(self, reason: str) -> None:
        self.reason = self.reason or reason

    def add(
        self,
        result: dict[str, Any] | None,
        key: str,
        phase: str,
        *,
        default: int | None = 0,
        fallback: str | None = None,
    ) -> None:
        if result is None:
            self.unknown(f"{phase}_partial_writes_unknown")
            return
        if key not in result and fallback and fallback in result:
            key = fallback
        if key not in result and not failed(result, {"degraded"}):
            if default is None:
                self.unknown(f"{key}_not_reported")
            else:
                self.confirmed += default
            return
        count = result.get(key)
        if count is None:
            self.confirmed += int(result.get(key + "_confirmed") or 0)
            self.unknown(str(result.get(key + "_reason") or f"{phase}_partial_writes_unknown"))
            return
        self.confirmed += int(count)

    def fields(self, key: str) -> dict[str, Any]:
        result = {key: self.value}
        if self.reason is not None:
            result[key + "_reason"] = self.reason
            result[key + "_confirmed"] = self.confirmed
        return result


def normalize_settlement(result: Any) -> dict[str, Any] | None:
    """Only confirmed deltas and explicit skips can unlock the next cohort."""
    if not isinstance(result, dict):
        return None
    row = dict(result)
    for key in ("filled_count", "rejected_count"):
        if key not in row:
            if row.get("status") == "skipped":
                continue
            row[key] = None
            row.setdefault(key + "_reason", key + "_not_reported")
        elif row[key] is not None:
            count = row[key]
            if isinstance(count, str) and count.strip().isdecimal():
                count = int(count.strip())
            if type(count) is not int or count < 0:
                row[key] = None
                row.setdefault(key + "_reason", key + "_invalid")
            else:
                row[key] = count
    return row


@dataclass
class SettlementProgress:
    filled: WriteCount = field(default_factory=WriteCount)
    rejected: WriteCount = field(default_factory=WriteCount)
    items: list[dict[str, Any]] = field(default_factory=list)
    errors: int = 0

    def record(self, result: dict[str, Any] | None) -> None:
        default = 0 if result and result.get("status") == "skipped" else None
        self.filled.add(result, "filled_count", "settlement", default=default)
        self.rejected.add(result, "rejected_count", "settlement", default=default)
        if result is not None:
            self.items.append(result)

    def summary(self) -> dict[str, Any]:
        return {
            "evaluated": len(self.items),
            **self.filled.fields("filled"),
            **self.rejected.fields("rejected"),
            "errors": self.errors,
            "items": self.items[:50],
        }

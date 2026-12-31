"""Read current event evidence and derive bounded, reproducible research targets."""
from __future__ import annotations

from collections import Counter
import inspect
import json
import math
import os
from typing import Any

from ..domain.constants import OPPORTUNITY_TARGET_SYMBOLS_PER_TASK
from ..domain.event_evidence import event_revision, event_task_id, event_tokens, evidence_problem, evidence_time_problem

_SOURCE = "market_events_normalized"


def _clip_score(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(0.0, min(1.0, number))


def _compact_text(value: Any, *, limit: int) -> str:
    return " ".join(str(value or "").split())[: max(0, int(limit))]


def _event_strategy_preferences(*, direction: str, theme_name: str, opportunity_type: str) -> list[str]:
    from ._opportunity_event import _MarketOpportunityScannerEventMixin
    return _MarketOpportunityScannerEventMixin._event_strategy_preferences(
        direction=direction, theme_name=theme_name, opportunity_type=opportunity_type
    )



def _evidence(row: dict) -> dict:
    raw = row.get("evidence")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {"diagnostic_only": True, "diagnostic_reason": "invalid_event_evidence"}
    return raw if isinstance(raw, dict) else {}


def _anchor(cluster: dict) -> dict:
    evidence = _evidence(cluster)
    merged = {**cluster, **evidence}
    source = str(merged.get("source") or "").strip().lower()
    if not source and _SOURCE in event_tokens(cluster.get("source_types")):
        source = _SOURCE
    tier = str(merged.get("source_tier") or "unknown").lower()
    docs = event_tokens(merged.get("source_doc_uids"))
    anchor_id = str(merged.get("event_anchor_id") or cluster.get("event_id") or "").strip()
    summary = merged.get("validation_summary") or {}
    if not isinstance(summary, dict):
        summary = {}
    alpha = merged.get("alpha_confirmation_status") or summary.get("alpha_confirmation_status")
    reason = evidence_problem(cluster, evidence)
    if source != _SOURCE:
        reason = "not_normalized_event_source"
    elif tier not in {"tier_a", "tier_b"}:
        reason = "non_official_or_paid_source"
    elif not anchor_id:
        reason = "missing_event_anchor_id"
    elif not docs and reason != "direction_conflict":
        reason = "missing_source_doc_uids"
    elif not reason and merged.get("verified_event_anchor") is not True:
        reason = "unverified_event_anchor"
    elif not reason and cluster.get("status") != "active":
        reason = "inactive_event"
    return {
        "source": source or "unknown", "source_tier": tier, "source_doc_uids": docs,
        "event_anchor_id": anchor_id, "provider_chain": event_tokens(merged.get("provider_chain")),
        "reliability_score": merged.get("reliability_score"), "evidence_time": merged.get("evidence_time"),
        "available_at": merged.get("available_at"), "acquired_at": merged.get("acquired_at"),
        "normalized_event_status": merged.get("normalized_event_status"),
        "normalized_revision": merged.get("normalized_revision"),
        "validation_summary": summary,
        "occurrence_status": merged.get("occurrence_status") or summary.get("occurrence_status"),
        "alpha_confirmation_status": alpha,
        "confidence_cap_reason": merged.get("confidence_cap_reason") or summary.get("confidence_cap_reason"),
        "needs_alpha_confirmation": bool(merged.get("needs_alpha_confirmation") or alpha == "single_anchor_unconfirmed"),
        "conflict_count": int(reason == "direction_conflict"),
        "reason": reason, "verified": not reason,
    }


async def _read(method, *args, **kwargs):
    rows = method(*args, **kwargs)
    if inspect.isawaitable(rows):
        rows = await rows
    if not isinstance(rows, (list, tuple)) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid_event_rows")
    return rows


async def _current_problem(db, event_id, anchor, evidence, as_of, lookback_days):
    check = getattr(db, "get_market_event_evidence", None)
    if lookback_days is None and (as_of or callable(check)):
        lookback_days = max(1, min(365, int(os.environ.get("MARKET_EVENT_INGEST_NOTICE_DAYS") or 30)))
    # A standalone extraction without a clock can be replayed at a caller's
    # explicit instant. Materializing tasks always checks the cutoff again.
    for key in ("evidence_time", "available_at", "acquired_at"):
        if key != "evidence_time" and anchor.get(key) is None:
            continue
        problem = evidence_time_problem(anchor[key], as_of=as_of, lookback_days=lookback_days,
                                        defer_cutoff=not callable(check) and lookback_days is None)
        if problem:
            return problem
    if not callable(check):
        return None
    current = await check(event_id)
    row = current["event"]
    if not row:
        return "normalized_event_missing"
    problem = evidence_problem(row, row.get("metadata") or {})
    if problem or row.get("status") != "verified":
        return problem or "normalized_event_unverified"
    if event_revision(row) != anchor.get("normalized_revision"):
        return "superseded_event"
    docs = current["documents"]
    if any(key not in docs for key in anchor["source_doc_uids"]):
        return "source_document_missing"
    if not any(doc.get("source_tier") == anchor["source_tier"] and doc.get("crawl_status") == "ok"
               for doc in docs.values()):
        return "source_document_unverified"
    if evidence.get("document_checksums") != {key: doc.get("checksum") for key, doc in docs.items()}:
        return "source_document_changed"
    return None


def _valid_signal(cluster, anchor, theme, signal):
    if not theme or signal.get("event_id", cluster["event_id"]) != cluster["event_id"]:
        return False
    symbol = str(signal.get("symbol") or signal.get("code") or "").strip()
    if not symbol:
        return False
    for row, key in ((cluster, "entities"), (theme, "target_symbols")):
        if key in row and symbol not in event_tokens(row[key]):
            return False
    evidence = _evidence(signal)
    if evidence_problem(signal, evidence, theme):
        return False
    if anchor["normalized_revision"] and evidence.get("normalized_revision") != anchor["normalized_revision"]:
        return False
    for row in (signal, evidence, theme):
        for key in ("event_anchor_id", "source_tier", "evidence_time", "source_doc_uids", "normalized_revision"):
            if key in row and row[key] != anchor[key]:
                return False
        if row.get("direction") and cluster.get("direction") and row["direction"] != cluster["direction"]:
            return False
    try:
        return math.isfinite(float(signal["final_score"])) and 0 <= float(signal["final_score"]) <= 1
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _themes(collector, cluster, anchor, signals, definitions, rejected):
    by_code = {}
    for item in cluster.get("themes") or []:
        row = item if isinstance(item, dict) else {"theme_code": item}
        code = str(row.get("theme_code") or row.get("code") or row.get("theme") or "").strip()
        if code:
            by_code[code] = row
    grouped = {}
    for signal in signals:
        code = str(signal.get("theme_code") or "").strip()
        if not _valid_signal(cluster, anchor, by_code.get(code), signal):
            rejected["signal_evidence_mismatch"] += 1
            continue
        symbol = str(signal.get("symbol") or signal.get("code")).strip()
        grouped.setdefault(code, {})[symbol] = signal
    themes = []
    for code, rows in grouped.items():
        source = by_code[code]
        name = source.get("theme_name") or definitions.get(code, {}).get("theme_name") or code
        direction = source.get("direction") or cluster.get("direction") or "neutral"
        prefs = _event_strategy_preferences(
            direction=direction, theme_name=name,
            opportunity_type="factor_acceleration" if "factor" in code.lower() else "sector_breakout",
        )
        symbols = sorted(rows, key=lambda s: (-float(rows[s]["final_score"]), s))
        targets = symbols[:OPPORTUNITY_TARGET_SYMBOLS_PER_TASK]
        scores = [float(row["final_score"]) for row in rows.values()]
        reasons = [_compact_text(row.get("rationale") or _evidence(row).get("summary"), limit=100)
                   for row in rows.values()]
        themes.append({
            **anchor, "theme_code": code, "theme_name": name, "direction": direction,
            "task_id": event_task_id(cluster["event_id"], code),
            "horizon": cluster.get("horizon") or "swing_5_20d", "signal_count": len(symbols),
            "target_symbols": targets, "strategy_preferences": prefs, "preferred_strategy_types": list(prefs),
            "allowed_strategy_types": [], "target_symbol_policy": "strict_intersection",
            "universe_expansion_policy": "allow_same_theme_only", "preference_strength": "medium",
            "preference_reason": f"event_evidence:{code}:{direction}", "validation_focus": "event_target_only",
            "supporting_reasons": list(dict.fromkeys(filter(None, reasons)))[:4],
            "score_summary": {
                "avg_final_score": round(sum(scores) / len(scores), 4), "max_final_score": max(scores),
                "top_symbols": targets,
            },
        })
    return sorted(themes, key=lambda t: (-t["score_summary"]["avg_final_score"], -t["signal_count"], t["theme_code"]))


def _summarize(events, diagnostics, anchors, rejected, errors, *, enabled=True):
    events.sort(key=lambda e: (-e["confidence"], -e["intensity"], -e["themes"][0]["score_summary"]["avg_final_score"]))
    visible = events[:6]
    themes = [theme for event in visible for theme in event["themes"]]
    unknown = bool(not enabled or (errors and not events and any(e["stage"] != "themes" for e in errors)))
    reasons = Counter(row["reason"] for row in diagnostics)
    status = "unavailable" if not enabled else "failed" if unknown else "partial" if errors else "ok" if anchors else "empty"
    payload = {
        "enabled": enabled, "read_status": status, "errors": errors,
        "event_count": None if unknown else len(visible), "events": visible,
        "diagnostic_events": diagnostics, "diagnostic_event_count": len(diagnostics),
        "active_theme_count": None if unknown else len(themes),
        "signal_count": None if unknown else sum(t["signal_count"] for t in themes),
        "tasks_ready_count": None if unknown else len(themes),
        "ready_task_ids": [t["task_id"] for t in themes],
        "ready_event_ids": [event["event_id"] for event in visible],
        "pending_confirmation_count": sum(int(event["needs_alpha_confirmation"]) for event in visible),
        "rejected_signal_count": sum(rejected.values()), "reason_counts": dict(reasons + rejected),
        "event_source_counts": dict(Counter(a["source"] for a in anchors)),
        "source_tier_counts": dict(Counter(a["source_tier"] for a in anchors)),
        "verified_event_count": None if unknown else sum(a["verified"] for a in anchors),
        "provisional_event_count": sum(a["normalized_event_status"] in {"provisional", "degraded"} for a in anchors),
        "single_anchor_event_count": sum(a["alpha_confirmation_status"] == "single_anchor_unconfirmed" for a in anchors),
        "multi_source_confirmed_event_count": sum(a["alpha_confirmation_status"] == "confirmed" for a in anchors),
        "conflict_event_count": reasons["direction_conflict"],
        "news_only_rejected_count": reasons["news_only_rejected"] + reasons["non_official_or_paid_source"],
        "stale_event_count": reasons["stale_event"], "post_hoc_rejected_count": reasons["post_hoc_rejected"],
        "read_limits": {"active": 8, "diagnostic": 8, "signals_per_event": 24, "events": 6, "themes_per_event": 4},
        "events_omitted": len(events) - len(visible),
    }
    details = {k: v for k, v in payload.items() if k not in {"events", "diagnostic_events"}}
    source_status = "optional_unavailable" if not enabled else "fallback" if errors else "success"
    return payload, source_status, errors[0]["reason"] if errors else None, details


async def collect_event_snapshot(collector, db, *, as_of=None, lookback_days=None):
    clusters = getattr(db, "list_factory_event_clusters", None)
    signals = getattr(db, "list_factory_event_signals", None)
    definitions = getattr(db, "list_factory_theme_definitions", None)
    events, diagnostics, anchors, rejected, errors = [], [], [], Counter(), []
    if not callable(clusters):
        errors.append({"stage": "clusters", "reason": "event_clusters_unavailable"})
        return _summarize(events, diagnostics, anchors, rejected, errors, enabled=False)
    try:
        active = await _read(clusters, status="active", limit=8)
        diagnostic = await _read(clusters, status="diagnostic", limit=8)
    except Exception as exc:
        errors.append({"stage": "clusters", "reason": "event_clusters_read_failed", "error": str(exc)})
        return _summarize(events, diagnostics, anchors, rejected, errors)
    names = {}
    if callable(definitions):
        try:
            names = {d.get("theme_code"): d for d in await _read(definitions, active_only=True, limit=256)}
        except Exception as exc:
            errors.append({"stage": "themes", "reason": "theme_definitions_read_failed", "error": str(exc)})
    # Prefer a diagnostic observation if the same event changed between these reads.
    indexed = {row.get("event_id"): row for row in [*active, *diagnostic]}
    for uid, row in indexed.items():
        if not uid:
            diagnostics.append({"reason": "missing_event_id"})
            continue
        anchor = _anchor(row)
        anchors.append(anchor)
        reason = anchor["reason"]
        if not reason:
            try:
                reason = await _current_problem(db, uid, anchor, _evidence(row), as_of, lookback_days)
            except Exception as exc:
                reason = "event_evidence_read_failed"
                errors.append({"stage": "evidence", "event_id": uid, "reason": reason, "error": str(exc)})
        anchor["verified"] = not reason
        base = {"event_id": uid, "event_type": row.get("event_type"),
                "event_name": row.get("event_name") or row.get("summary") or uid}
        if not reason:
            try:
                raw = await _read(signals, event_id=uid, limit=24)
                evidence = {k: v for k, v in anchor.items() if k not in {"verified", "reason"}}
                evidence["verified_event_anchor"] = True
                themes = _themes(collector, row, evidence, raw, names, rejected)
                if not themes:
                    reason = "no_matching_event_signals"
            except Exception as exc:
                reason = "event_signals_read_failed" if callable(signals) else "event_signals_unavailable"
                errors.append({"stage": "signals", "event_id": uid, "reason": reason, "error": str(exc)})
        if reason:
            diagnostics.append({**base, **anchor, "event_validation_summary": anchor["validation_summary"], "reason": reason})
            continue
        events.append({
            **base, **evidence, "themes": themes[:4], "direction": row.get("direction") or "neutral",
            "horizon": row.get("horizon") or "swing_5_20d", "intensity": _clip_score(row.get("intensity")),
            "confidence": _clip_score(row.get("confidence")), "occurred_at": row.get("occurred_at"),
            "last_seen_at": row.get("last_seen_at"), "summary": _compact_text(
                row.get("summary") or base["event_name"], limit=160
            ),
        })
    return _summarize(events, diagnostics, anchors, rejected, errors)

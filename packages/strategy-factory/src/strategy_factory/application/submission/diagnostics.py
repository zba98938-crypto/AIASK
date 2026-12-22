"""Diagnostic observation eligibility, duplicate checks and per-batch quota."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any, Optional

from ...domain.targets import _normalize_target_codes
from .._runtime_toggles import (
    diagnostic_observation_batch_limit as _diagnostic_observation_batch_limit,
)
from .._runtime_toggles import (
    diagnostic_observation_dedupe_enabled as _diagnostic_observation_dedupe_enabled,
)
from .._runtime_toggles import (
    diagnostic_observation_enabled as _diagnostic_observation_enabled,
)
from .._runtime_toggles import (
    diagnostic_observation_final_status as _diagnostic_observation_final_status,
)
from .._runtime_toggles import (
    diagnostic_observation_health_guard_enabled as _diagnostic_observation_health_guard_enabled,
)
from .._runtime_toggles import (
    diagnostic_observation_health_max_age_hours as _diagnostic_observation_health_max_age_hours,
)
from .._runtime_toggles import (
    diagnostic_observation_min_trade_count as _diagnostic_observation_min_trade_count,
)
from .._runtime_toggles import (
    diagnostic_observation_min_win_rate as _diagnostic_observation_min_win_rate,
)
from .._runtime_toggles import (
    diagnostic_observation_ttl_days as _diagnostic_observation_ttl_days,
)
from .._runtime_toggles import observe_first_enabled as _observe_first_enabled
from .evidence import _compact_unique
from .repository import optional_call

logger = logging.getLogger(__name__)


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if value in (None, "", [], {}):
            return default
        return float(value)
    except Exception:
        return default


def _safe_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        if value in (None, "", [], {}):
            return default
        return int(float(value))
    except Exception:
        return default


def _diagnostic_reason_codes(gate: Optional[dict[str, Any]]) -> list[str]:
    payload = dict(gate or {})
    values: list[Any] = []
    for key in (
        "reason_codes",
        "reasons",
        "admission_block_reasons",
        "warning_codes",
        "warnings",
    ):
        raw = payload.get(key)
        if isinstance(raw, (list, tuple, set)):
            values.extend(raw)
        elif raw not in (None, "", [], {}):
            values.append(raw)
    return _compact_unique([str(item or "").strip().lower() for item in values], limit=32)


def _diagnostic_metric(
    candidate: dict[str, Any],
    metrics: Optional[dict[str, Any]],
    gate: Optional[dict[str, Any]],
    *keys: str,
) -> Any:
    sources = [
        dict(metrics or {}),
        dict(candidate.get("backtest_metrics") or {}),
        dict((candidate.get("backtest_result") or {}).get("metrics") or {}),
        dict(gate or {}),
    ]
    for source in sources:
        for key in keys:
            if source.get(key) not in (None, "", [], {}):
                return source.get(key)
    return None


def _parse_win_rate_from_reason(reason: str) -> Optional[float]:
    token = str(reason or "").strip().lower()
    if not token.startswith("win_rate_"):
        return None
    nums = re.findall(r"\d+", token)
    if len(nums) < 2:
        return None
    try:
        return float(f"{int(nums[0])}.{nums[1]}")
    except Exception as _swallowed:
        logger.warning("Cannot parse diagnostic win rate (%s): %s", type(_swallowed).__name__, _swallowed)
        return None


def _diagnostic_observation_target_symbols(candidate: dict[str, Any]) -> list[str]:
    payload = dict(candidate or {})
    params = dict(payload.get("params") or {})
    return _normalize_target_codes(
        [
            payload.get("target_symbols"),
            payload.get("stock_pool"),
            params.get("target_symbols"),
            params.get("stock_pool"),
            (params.get("dsl") or {}).get("metadata") if isinstance(params.get("dsl"), dict) else None,
        ],
        limit=16,
    )


_DIAGNOSTIC_FINGERPRINT_VOLATILE_KEYS = {
    "id",
    "strategy_id",
    "trace_id",
    "prediction_trace_id",
    "correlation_id",
    "task_run_id",
    "factory_run_id",
    "experiment_id",
    "source_run_id",
    "created_at",
    "updated_at",
    "generated_at",
    "timestamp",
    "source_candidate_artifact_id",
    "source_generation_artifact_id",
    "source_validation_artifact_id",
    "candidate_memory_record_id",
    "multiple_testing_registry_record_id",
}


def _diagnostic_observation_stable_value(value: Any) -> Any:
    if isinstance(value, dict):
        stable: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key or "").strip()
            if not key or key in _DIAGNOSTIC_FINGERPRINT_VOLATILE_KEYS:
                continue
            cleaned = _diagnostic_observation_stable_value(raw_value)
            if cleaned in (None, "", [], {}):
                continue
            stable[key] = cleaned
        return stable
    if isinstance(value, (list, tuple)):
        cleaned_items = [_diagnostic_observation_stable_value(item) for item in list(value)]
        return [item for item in cleaned_items if item not in (None, "", [], {})]
    return value


def _diagnostic_observation_core_params(candidate: dict[str, Any]) -> dict[str, Any]:
    payload = dict(candidate or {})
    params = dict(payload.get("params") or {})
    core_keys = (
        "fast_window",
        "slow_window",
        "short_window",
        "long_window",
        "lookback",
        "lookback_days",
        "period",
        "period_days",
        "rebalance_days",
        "holding_days",
        "holding_period",
        "threshold",
        "entry_threshold",
        "exit_threshold",
        "factor_name",
        "factor_names",
        "factor_weights",
        "signal_rule",
        "dsl",
    )
    compact: dict[str, Any] = {}
    for key in core_keys:
        value = params.get(key, payload.get(key))
        if value in (None, "", [], {}):
            continue
        stable_value = _diagnostic_observation_stable_value(value)
        if stable_value not in (None, "", [], {}):
            compact[key] = stable_value
    for key in ("logic_signature", "dsl_signature", "factor_signature", "entry_exit_signature"):
        value = payload.get(key) or params.get(key)
        if value not in (None, "", [], {}):
            compact[key] = value
    return compact


def _diagnostic_observation_fingerprint(candidate: dict[str, Any], reason: str) -> str:
    payload = dict(candidate or {})
    params = dict(payload.get("params") or {})
    provenance = dict(payload.get("candidate_provenance") or params.get("candidate_provenance") or {})
    fingerprint_payload = {
        "strategy_type": str(payload.get("strategy_type") or "").strip().lower(),
        "candidate_family": str(
            provenance.get("candidate_family")
            or payload.get("candidate_family")
            or params.get("candidate_family")
            or ""
        )
        .strip()
        .lower(),
        "target_symbols": _diagnostic_observation_target_symbols(payload),
        "core_params": _diagnostic_observation_core_params(payload),
        "reason": str(reason or "diagnostic_observation").strip().lower(),
    }
    raw = json.dumps(fingerprint_payload, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
    return f"diag_{digest}"


def _has_gate_2_full_backtest_evidence(candidate: dict[str, Any]) -> bool:
    payload = dict(candidate or {})
    for key in (
        "gate_2_passed",
        "gate2_passed",
        "full_backtest_passed",
        "passed_full_backtest",
        "backtest_passed",
    ):
        if payload.get(key) is True:
            return True

    for key in ("backtest_outcome", "backtest_result", "raw_backtest_result"):
        outcome = dict(payload.get(key) or {})
        if outcome.get("passed") is True:
            return True
        if str(outcome.get("reason_code") or "").strip().lower() == "passed":
            return True

    metrics = dict(payload.get("backtest_metrics") or {})
    contract = dict(payload.get("backtest_metrics_contract") or metrics.get("backtest_metrics_contract") or {})
    for source in (metrics, contract):
        for key in (
            "gate_2_passed",
            "gate2_passed",
            "full_backtest_passed",
            "passed_full_backtest",
            "backtest_passed",
        ):
            if source.get(key) is True:
                return True
    return False


def _is_diagnostic_observation_candidate(
    gate: Optional[dict[str, Any]],
    candidate: Optional[dict[str, Any]],
    metrics: Optional[dict[str, Any]],
    *,
    refresh_existing: bool,
    read_only: bool,
) -> tuple[bool, Optional[str]]:
    gate_payload = dict(gate or {})
    candidate_payload = dict(candidate or {})
    if bool(gate_payload.get("passed")):
        return False, None
    if refresh_existing or read_only:
        return False, None
    dedup_result = dict(candidate_payload.get("dedup_result") or {})
    if not dedup_result:
        return False, None
    if bool(dedup_result.get("duplicate")) or bool(dedup_result.get("refresh_existing")):
        return False, None
    if not _has_gate_2_full_backtest_evidence(candidate_payload):
        return False, None
    gate_a_decision = (
        str(gate_payload.get("gate_a_decision") or candidate_payload.get("gate_a_decision") or "").strip().lower()
    )
    if gate_a_decision in {"reject", "revise"}:
        return False, None

    reason_codes = _diagnostic_reason_codes(gate_payload)
    hard_tokens = {
        "not_executable",
        "non_executable",
        "runtime_contract_missing",
        "missing_runtime_contract",
        "missing_runtime",
        "semantic_hard_fail",
        "data_missing",
        "missing_data",
        "insufficient_data",
        "max_drawdown_hard",
        "max_drawdown_exceeded",
        "multiple_testing_high_risk",
        "overfitting_high_risk",
        "overfit_high_risk",
        "precompile_reject",
        "generator_hard_reject",
    }
    if any(any(token in reason for token in hard_tokens) for reason in reason_codes):
        return False, None

    for raw in list(candidate_payload.get("hard_failures") or []):
        payload = dict(raw or {})
        decision = str(payload.get("decision") or payload.get("severity") or "").strip().lower()
        if decision in {"reject", "hard_fail", "error"}:
            return False, None
    for raw in list(candidate_payload.get("completion_issues") or []):
        payload = dict(raw or {})
        decision = str(payload.get("decision") or payload.get("severity") or "").strip().lower()
        if decision == "reject":
            return False, None

    trade_count = (
        _safe_int(
            _diagnostic_metric(
                candidate_payload, metrics, gate_payload, "trade_count", "trades_count", "total_trades"
            ),
            default=0,
        )
        or 0
    )
    min_trade_count = _diagnostic_observation_min_trade_count()
    if trade_count < min_trade_count:
        return False, None
    max_drawdown = abs(
        _safe_float(
            _diagnostic_metric(candidate_payload, metrics, gate_payload, "max_drawdown", "drawdown"),
            default=0.0,
        )
        or 0.0
    )
    if max_drawdown > 0.35:
        return False, None

    win_rate = _safe_float(
        _diagnostic_metric(candidate_payload, metrics, gate_payload, "win_rate", "avg_win_rate"),
        default=None,
    )
    parsed_win_rates = [_parse_win_rate_from_reason(reason) for reason in reason_codes]
    parsed_win_rates = [value for value in parsed_win_rates if value is not None]
    if win_rate is None and parsed_win_rates:
        win_rate = parsed_win_rates[0]
    min_win_rate = _diagnostic_observation_min_win_rate()
    if win_rate is not None and min_win_rate <= float(win_rate) < 0.40:
        return True, next((r for r in reason_codes if r.startswith("win_rate_")), "win_rate_near_threshold")

    allowed_fragments = (
        "weak_wf_ic_ir",
        "weak_pkf_ic",
        "weak_bootstrap_ci_lower",
    )
    for reason in reason_codes:
        if any(fragment in reason for fragment in allowed_fragments):
            return True, reason
        if reason.startswith("period_robustness_"):
            return True, reason
        if (reason.startswith("trade_count_") or "trade_count" in reason) and trade_count >= min_trade_count:
            return True, reason
    return False, None


def _diagnostic_observation_submission_action(
    base_action: Optional[dict[str, Any]],
    *,
    reason: str,
) -> dict[str, Any]:
    ttl_days = _diagnostic_observation_ttl_days()
    final_status = _diagnostic_observation_final_status()
    trigger_reason = "observe_first_intake" if _observe_first_enabled() else "diagnostic_observation_gate3_failed"
    action = dict(base_action or {})
    nested = dict(action.get("submission_action") or {})
    nested.update(
        {
            "type": "diagnostic",
            "trigger_reason": trigger_reason,
            "next_step": "diagnostic_observation",
            "submission_lane": "diagnostic_observation",
            "final_status": final_status,
            "completed": False,
            "diagnostic_observation": True,
            "diagnostic_reason": reason,
            "diagnostic_ttl_days": ttl_days,
            "admission_layer": "diagnostic",
        }
    )
    action.update(
        {
            "submission_action": nested,
            "submission_action_type": "diagnostic",
            "submission_action_trigger": trigger_reason,
            "submission_action_next_step": "diagnostic_observation",
            "submission_action_completed": False,
            "submission_lane": "diagnostic_observation",
            "final_status": final_status,
            "admission_decision": "diagnostic",
            "admission_layer": "diagnostic",
            "diagnostic_observation": True,
            "diagnostic_reason": reason,
            "diagnostic_reason_code": reason,
            "diagnostic_ttl_days": ttl_days,
        }
    )
    return action


class DiagnosticAdmission:
    """Claim diagnostic slots for one batch. Claims never cross concurrent batches."""

    def __init__(self):
        self._limit = max(1, int(_diagnostic_observation_batch_limit() or 0))
        self._fingerprints: set[str] = set()
        self._lock = asyncio.Lock()
        self._claimed = 0

    async def claim(self, *, fingerprint: str | None = None) -> bool:
        if not _diagnostic_observation_enabled():
            return False
        token = str(fingerprint or "").strip()
        async with self._lock:
            if self._claimed >= self._limit or (token and token in self._fingerprints):
                return False
            if token:
                self._fingerprints.add(token)
            self._claimed += 1
            return True

    async def guard(
        self,
        db,
        *,
        candidate: dict,
        reason: str,
        fingerprint: str,
    ) -> dict[str, Any]:
        guard = {
            "allowed": True,
            "reason": "accepted",
            "diagnostic_reason": str(reason or "diagnostic_observation"),
            "diagnostic_fingerprint": str(fingerprint or ""),
            "health_guard_enabled": _diagnostic_observation_health_guard_enabled(),
            "dedupe_enabled": _diagnostic_observation_dedupe_enabled(),
            "ttl_days": _diagnostic_observation_ttl_days(),
        }

        if _diagnostic_observation_health_guard_enabled():
            max_age_hours = _diagnostic_observation_health_max_age_hours()
            guard["health_max_age_hours"] = max_age_hours
            health = await optional_call(
                db,
                "get_incubation_factory_health",
                max_age_hours=max_age_hours,
            )
            if isinstance(health, dict):
                guard["incubation_factory_health"] = dict(health)
                if not bool(health.get("healthy")):
                    guard["allowed"] = False
                    guard["reason"] = "incubation_factory_stale"
                    return guard
            else:
                guard["incubation_factory_health"] = {
                    "supported": False,
                    "healthy": True,
                }

        if _diagnostic_observation_dedupe_enabled() and fingerprint:
            existing = await optional_call(
                db,
                "find_active_diagnostic_observation_by_fingerprint",
                str(fingerprint),
                ttl_days=_diagnostic_observation_ttl_days(),
            )
            if existing:
                payload = dict(existing or {})
                guard["allowed"] = False
                guard["reason"] = "diagnostic_fingerprint_duplicate"
                guard["existing_strategy_id"] = payload.get("id") or payload.get("strategy_id")
                guard["existing_account_id"] = payload.get("diagnostic_account_id") or payload.get("account_id")
                return guard

        return guard

    async def consider(self, db, *, gate, candidate, metrics, refresh_existing, read_only, submission_action):
        submission_lane = str(submission_action.get("submission_lane") or "deferred_submission")
        final_status = str(submission_action.get("final_status") or "submitted")
        diagnostic_ok, diagnostic_reason = (False, None)
        if not bool(submission_action.get("wide_intake_admitted")):
            diagnostic_ok, diagnostic_reason = _is_diagnostic_observation_candidate(
                gate,
                candidate,
                metrics,
                refresh_existing=refresh_existing,
                read_only=read_only,
            )
        diagnostic_guard: dict[str, Any] = {}
        diagnostic_fingerprint = ""
        if diagnostic_ok:
            diagnostic_reason = diagnostic_reason or "diagnostic_observation"
            diagnostic_fingerprint = _diagnostic_observation_fingerprint(candidate, diagnostic_reason)
            diagnostic_guard = await self.guard(
                db,
                candidate=candidate,
                reason=diagnostic_reason,
                fingerprint=diagnostic_fingerprint,
            )
        if (
            diagnostic_ok
            and bool(diagnostic_guard.get("allowed"))
            and await self.claim(fingerprint=diagnostic_fingerprint)
        ):
            submission_action = _diagnostic_observation_submission_action(
                submission_action,
                reason=diagnostic_reason,
            )
            submission_lane = str(submission_action.get("submission_lane") or "diagnostic_observation")
            final_status = str(submission_action.get("final_status") or "submitted")
            diagnostic_params = {
                "admission_layer": "diagnostic",
                "diagnostic_observation": True,
                "diagnostic_fingerprint": diagnostic_fingerprint,
                "diagnostic_guard": dict(diagnostic_guard or {}),
                "diagnostic_reason": diagnostic_reason,
                "diagnostic_reason_code": diagnostic_reason,
                "diagnostic_ttl_days": _diagnostic_observation_ttl_days(),
                "source_lane": "diagnostic_observation",
            }
            nested_action = dict(submission_action.get("submission_action") or {})
            nested_action.update(diagnostic_params)
            submission_action = {
                **dict(submission_action or {}),
                **diagnostic_params,
                "submission_action": nested_action,
            }
            candidate = {
                **dict(candidate or {}),
                **diagnostic_params,
                "params": {
                    **dict(candidate.get("params") or {}),
                    **diagnostic_params,
                },
            }
        return candidate, submission_action, submission_lane, final_status

"""Execution playbook, observation defaults and admission inputs."""

from __future__ import annotations

from typing import Any, Optional

from ...contracts.candidate_contract import candidate_contract_value
from ...domain.targets import _non_tradable_index_target_codes
from .._runtime_toggles import observe_d_grade_enabled as _observe_d_grade_enabled
from .._runtime_toggles import validation_grade_at_least as _validation_grade_at_least
from .._runtime_toggles import (
    wide_intake_observe_enabled as _wide_intake_observe_enabled,
)
from ..quality_gates import _VALID_STRATEGY_TYPES
from ..services.admission_authority import SubmissionAdmissionAuthority

_RUNTIME_BOOTSTRAP_REQUIRED_FIELDS = (
    "holding_horizon",
    "trade_plan",
    "risk_rules",
    "execution_assumptions",
)
_EMPTY_CONTRACT_VALUES = (None, "", [], {})


class AdmissionPlan:
    """Derive execution inputs and defer admission to SubmissionAdmissionAuthority."""

    @staticmethod
    def _normalized_validation_grade(gate: Optional[dict[str, Any]]) -> str:
        normalized_gate = dict(gate or {})
        return (
            str(
                normalized_gate.get("effective_validation_grade")
                or normalized_gate.get("validation_grade")
                or normalized_gate.get("raw_validation_grade")
                or ""
            )
            .strip()
            .upper()
        )

    @staticmethod
    def _strategy_type_registered(candidate: Optional[dict[str, Any]]) -> bool:
        strategy_type = (
            str(
                candidate_contract_value(candidate or {}, "strategy_type")
                or dict(candidate or {}).get("strategy_type")
                or ""
            )
            .strip()
            .lower()
        )
        return bool(strategy_type) and strategy_type in _VALID_STRATEGY_TYPES

    @staticmethod
    def _default_runtime_holding_horizon(strategy_type: str) -> dict[str, Any]:
        normalized = str(strategy_type or "").strip().lower()
        if normalized in {"quality_factor", "value_factor"}:
            return {"min_days": 30, "max_days": 84, "cooldown_window_days": 7}
        if normalized in {"momentum", "ma_cross", "volatility_breakout"}:
            return {"min_days": 14, "max_days": 48, "cooldown_window_days": 5}
        return {"min_days": 5, "max_days": 20, "cooldown_window_days": 5}

    @staticmethod
    def _default_runtime_trade_plan(strategy_type: str) -> dict[str, Any]:
        normalized = str(strategy_type or "").strip().lower()
        if normalized == "momentum":
            return {
                "entry_bias": "trend_persistence_confirmation",
                "exit_bias": "false_breakout_or_momentum_decay",
            }
        if normalized == "ma_cross":
            return {
                "entry_bias": "adaptive_cross_with_volume_confirmation",
                "exit_bias": "range_reentry_or_cross_failure",
            }
        if normalized in {"quality_factor", "value_factor"}:
            return {
                "entry_bias": "cross_sectional_rank",
                "exit_bias": "rank_decay_or_periodic_rebalance",
            }
        return {
            "entry_bias": "signal_confirmed",
            "exit_bias": "signal_or_time_stop",
        }

    @classmethod
    def _default_runtime_risk_rules(cls, strategy_type: str, holding_horizon: dict[str, Any]) -> dict[str, Any]:
        normalized = str(strategy_type or "").strip().lower()
        max_holding_days = int(holding_horizon.get("max_days") or 20)
        if normalized in {"quality_factor", "value_factor"}:
            return {
                "stop_loss_pct": 0.08,
                "take_profit_pct": 0.18,
                "max_holding_days": max(max_holding_days, 42),
                "cooldown_days": max(5, int(holding_horizon.get("cooldown_window_days") or 7)),
            }
        return {
            "stop_loss_pct": 0.10,
            "take_profit_pct": 0.20,
            "max_holding_days": max_holding_days,
            "cooldown_days": max(3, int(holding_horizon.get("cooldown_window_days") or 5)),
        }

    @staticmethod
    def _default_runtime_incubation_policy(holding_horizon: dict[str, Any]) -> dict[str, Any]:
        max_days = max(8, int(dict(holding_horizon or {}).get("max_days") or 20))
        expected_trade_count = max(4.0, min(12.0, 252.0 / float(max_days)))
        warmup_target_signals = max(4, min(8, int(round(expected_trade_count / 2.5)) or 4))
        warmup_soft_timeout_days = max(5, min(18, int(round(max(5, warmup_target_signals * 2.0)))))
        warmup_hard_timeout_days = max(20, min(45, int(round(max(20, warmup_target_signals * 5.0)))))
        warmup_max_days = max(
            30, min(60, int(round(max(warmup_hard_timeout_days + 10, warmup_soft_timeout_days + 15))))
        )
        return {
            "warmup_target_signals": warmup_target_signals,
            "warmup_soft_timeout_days": warmup_soft_timeout_days,
            "warmup_hard_timeout_days": warmup_hard_timeout_days,
            "warmup_max_days": warmup_max_days,
        }

    @staticmethod
    def _default_runtime_execution_assumptions() -> dict[str, Any]:
        return {
            "commission_rate": 0.00025,
            "slippage_bps": 5,
            "tradability_filter": True,
            "slippage_model": "fixed",
        }

    @classmethod
    def _runtime_playbook_from_contract(cls, candidate: Optional[dict[str, Any]]) -> dict[str, Any]:
        payload = dict(candidate or {})
        playbook = dict(candidate_contract_value(payload, "runtime_playbook", {}) or {})
        if playbook:
            return playbook
        holding_horizon = dict(candidate_contract_value(payload, "holding_horizon", {}) or {})
        trade_plan = dict(candidate_contract_value(payload, "trade_plan", {}) or {})
        risk_rules = dict(candidate_contract_value(payload, "risk_rules", {}) or {})
        execution_assumptions = dict(candidate_contract_value(payload, "execution_assumptions", {}) or {})
        portfolio_spec = dict(candidate_contract_value(payload, "portfolio_spec", {}) or {})
        if not holding_horizon and not trade_plan and not risk_rules and not execution_assumptions:
            return {}

        strategy_type = str(payload.get("strategy_type") or "").strip().lower()
        stop_loss_pct = abs(float(risk_rules.get("stop_loss_pct") or risk_rules.get("stop_loss") or 0.08) or 0.08)
        take_profit_pct = abs(
            float(
                risk_rules.get("take_profit_pct")
                or risk_rules.get("take_profit")
                or max(stop_loss_pct * 2.0, 0.12)
            )
            or max(stop_loss_pct * 2.0, 0.12)
        )
        time_stop_days = max(1, int(risk_rules.get("max_holding_days") or holding_horizon.get("max_days") or 20))
        cooldown_days = max(
            1,
            int(
                risk_rules.get("cooldown_days")
                or risk_rules.get("cooldown_window_days")
                or trade_plan.get("cooldown_window_days")
                or holding_horizon.get("cooldown_window_days")
                or 5
            ),
        )
        max_position_pct = min(
            0.35,
            max(
                0.02,
                float(portfolio_spec.get("max_position_pct") or risk_rules.get("max_position_pct") or 0.18)
                or 0.18,
            ),
        )
        family = "default"
        if strategy_type in {"momentum", "ma_cross", "volatility_breakout", "event_structure_breakout"}:
            family = "trend"
        elif strategy_type in {"quality_factor", "value_factor"}:
            family = "slow_factor"
            time_stop_days = max(time_stop_days, 42)
        failure_exit_rule = (
            "opposite_signal_or_breakout_failure"
            if family == "trend"
            else "quality_drift_or_rank_decay"
            if family == "slow_factor"
            else "signal_or_time_stop"
        )
        playbook = {
            "entry_policy": {
                "order_style": "marketable_limit",
                "signal_validity_days": max(1, min(5, max(1, time_stop_days // 5))),
                "max_slippage_bps": float(
                    execution_assumptions.get("max_slippage_bps")
                    or execution_assumptions.get("slippage_bps")
                    or 5.0
                ),
                "tradability_guard": bool(
                    execution_assumptions.get("tradability_filter")
                    if execution_assumptions.get("tradability_filter") is not None
                    else True
                ),
            },
            "exit_policy": {
                "initial_stop_loss_pct": round(max(0.02, stop_loss_pct), 4),
                "take_profit_pct": round(max(take_profit_pct, stop_loss_pct), 4),
                "trailing_stop_pct": round(
                    max(0.03, min(stop_loss_pct * (0.8 if family == "trend" else 1.0), 0.12)), 4
                ),
                "trailing_activation_profit_pct": round(max(stop_loss_pct, 0.05), 4),
                "time_stop_days": int(time_stop_days),
                "failure_exit_rule": failure_exit_rule,
            },
            "adverse_move_policy": {
                "loss_bands": [
                    {
                        "threshold_pct": round(max(0.01, stop_loss_pct * 0.5), 4),
                        "action": "hold",
                        "label": "soft_drawdown_watch",
                    },
                    {
                        "threshold_pct": round(max(0.02, stop_loss_pct), 4),
                        "action": "reduce" if family == "slow_factor" else "exit",
                        "label": "primary_stop_band",
                    },
                    {
                        "threshold_pct": round(max(0.03, stop_loss_pct * 1.2), 4),
                        "action": "freeze_reentry",
                        "label": "hard_stop_band",
                    },
                ],
                "average_down": "forbid",
                "freeze_after_stop": True,
                "reduce_on_drawdown": family == "slow_factor",
            },
            "reentry_policy": {
                "cooldown_days": int(cooldown_days),
                "reclaim_condition": (
                    "reclaim_fast_ma_and_break_recent_high"
                    if family == "trend"
                    else "recover_rank_and_trend_alignment"
                    if family == "slow_factor"
                    else "signal_reconfirm_after_cooldown"
                ),
                "max_retries_per_20d": 1 if family == "slow_factor" else 2,
            },
            "position_policy": {
                "budget_mode": "fixed_fraction",
                "base_budget_pct": 0.05 if family == "slow_factor" else 0.04,
                "max_position_pct": round(max_position_pct, 4),
                "max_concurrent_positions": 2 if family in {"trend", "slow_factor"} else 1,
                "scale_in": {"enabled": False, "mode": "forbid"},
                "scale_out": {
                    "enabled": family == "slow_factor",
                    "mode": "reduce_then_exit" if family == "slow_factor" else "take_profit_or_trailing",
                },
            },
            "incubation_policy": cls._default_runtime_incubation_policy(holding_horizon),
        }
        return playbook

    @classmethod
    def _ensure_runtime_playbook(cls, candidate: Optional[dict[str, Any]]) -> dict[str, Any]:
        payload = dict(candidate or {})
        params = dict(payload.get("params") or {})
        strategy_type = str(payload.get("strategy_type") or "").strip().lower()
        holding_horizon = dict(candidate_contract_value(payload, "holding_horizon", {}) or {})
        if not holding_horizon:
            holding_horizon = cls._default_runtime_holding_horizon(strategy_type)
        trade_plan = dict(candidate_contract_value(payload, "trade_plan", {}) or {})
        if not trade_plan:
            trade_plan = cls._default_runtime_trade_plan(strategy_type)
        risk_rules = dict(candidate_contract_value(payload, "risk_rules", {}) or {})
        if not risk_rules:
            risk_rules = cls._default_runtime_risk_rules(strategy_type, holding_horizon)
        execution_assumptions = dict(candidate_contract_value(payload, "execution_assumptions", {}) or {})
        if not execution_assumptions:
            execution_assumptions = cls._default_runtime_execution_assumptions()
        payload["holding_horizon"] = holding_horizon
        payload["trade_plan"] = trade_plan
        payload["risk_rules"] = risk_rules
        payload["execution_assumptions"] = execution_assumptions
        params.update(
            {
                "holding_horizon": dict(holding_horizon),
                "trade_plan": dict(trade_plan),
                "risk_rules": dict(risk_rules),
                "execution_assumptions": dict(execution_assumptions),
            }
        )
        playbook = cls._runtime_playbook_from_contract(payload)
        if not playbook:
            payload["params"] = params
            return payload
        params["runtime_playbook"] = dict(playbook)
        payload["params"] = params
        payload["runtime_playbook"] = dict(playbook)
        return payload

    @classmethod
    def _apply_gate_runtime_context(
        cls,
        candidate: Optional[dict[str, Any]],
        gate: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        payload = cls._ensure_runtime_playbook(candidate)
        normalized_gate = dict(gate or {})
        params = dict(payload.get("params") or {})
        runtime_field_names = (
            "execution_semantic_mode",
            "execution_semantic_gap",
            "execution_semantic_gap_reasons",
            "dsl_required",
            "dsl_compiled",
            "semantic_runtime_match",
            "runtime_family_data_source",
            "proxy_runtime_used",
            "diagnostic_only",
            "execution_readiness_tier",
            "semantic_contract_missing_fields",
            "trade_prediction_contract_status",
            "trade_prediction_contract_hash",
            "trade_prediction_contract_missing_fields",
            "trade_prediction_contract_reject_reasons",
            "trade_prediction_contract_observation_gap",
        )

        def _copy_runtime_value(value: Any) -> Any:
            if isinstance(value, dict):
                return dict(value)
            if isinstance(value, list):
                return list(value)
            return value

        for field_name in runtime_field_names:
            if field_name not in normalized_gate:
                continue
            value = normalized_gate.get(field_name)
            if value in _EMPTY_CONTRACT_VALUES:
                continue
            copied = _copy_runtime_value(value)
            payload[field_name] = copied
            params[field_name] = _copy_runtime_value(value)
        payload["params"] = params
        return payload

    @classmethod
    def _runtime_bootstrap_context(
        cls,
        gate: Optional[dict[str, Any]],
        *,
        candidate: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        normalized_gate = dict(gate or {})
        payload = cls._apply_gate_runtime_context(candidate, normalized_gate)
        validation_grade = cls._normalized_validation_grade(normalized_gate)
        strategy_type_registered = cls._strategy_type_registered(payload)
        missing_runtime_fields = [
            field_name
            for field_name in _RUNTIME_BOOTSTRAP_REQUIRED_FIELDS
            if candidate_contract_value(payload, field_name) in _EMPTY_CONTRACT_VALUES
        ]
        runtime_playbook_present = bool(candidate_contract_value(payload, "runtime_playbook", {}))
        execution_semantic_mode = (
            str(candidate_contract_value(payload, "execution_semantic_mode") or "").strip().lower() or None
        )
        execution_semantic_gap = bool(candidate_contract_value(payload, "execution_semantic_gap"))
        execution_semantic_gap_reasons = [
            str(item or "").strip()
            for item in list(candidate_contract_value(payload, "execution_semantic_gap_reasons", []) or [])
            if str(item or "").strip()
        ]
        dsl_required = bool(candidate_contract_value(payload, "dsl_required"))
        dsl_compiled = bool(candidate_contract_value(payload, "dsl_compiled"))
        semantic_runtime_match = bool(candidate_contract_value(payload, "semantic_runtime_match", True))
        runtime_family_data_source = (
            str(candidate_contract_value(payload, "runtime_family_data_source") or "").strip().lower() or None
        )
        proxy_runtime_used = bool(candidate_contract_value(payload, "proxy_runtime_used"))
        diagnostic_only = bool(candidate_contract_value(payload, "diagnostic_only"))
        execution_readiness_tier = (
            str(candidate_contract_value(payload, "execution_readiness_tier") or "").strip().lower() or None
        )
        semantic_contract_missing_fields = [
            str(item or "").strip()
            for item in list(candidate_contract_value(payload, "semantic_contract_missing_fields", []) or [])
            if str(item or "").strip()
        ]
        trade_prediction_contract_status = (
            str(candidate_contract_value(payload, "trade_prediction_contract_status") or "").strip().lower()
        )
        trade_prediction_contract_hash = str(
            candidate_contract_value(payload, "trade_prediction_contract_hash") or ""
        ).strip()
        trade_prediction_contract = dict(candidate_contract_value(payload, "trade_prediction_contract", {}) or {})
        trade_prediction_contract_reject_reasons = [
            str(item or "").strip().lower()
            for item in list(
                candidate_contract_value(payload, "trade_prediction_contract_reject_reasons", []) or []
            )
            if str(item or "").strip()
        ]
        trade_prediction_contract_observation_gap = False
        if trade_prediction_contract_status != "ready":
            source = str(trade_prediction_contract.get("contract_source") or "").strip().lower()
            invalid_reasons = [
                reason for reason in trade_prediction_contract_reject_reasons if reason.startswith("invalid:")
            ]
            derived_gap_reasons = {"invalid:direction", "invalid:confidence"}
            missing_gap_reasons = {"missing:direction", "missing:confidence"}
            missing_reasons = [
                reason for reason in trade_prediction_contract_reject_reasons if reason.startswith("missing:")
            ]
            trade_prediction_contract_observation_gap = bool(
                source != "explicit"
                and trade_prediction_contract_reject_reasons
                and not any(reason not in derived_gap_reasons for reason in invalid_reasons)
                and not any(reason not in missing_gap_reasons for reason in missing_reasons)
                and (
                    any(reason in missing_gap_reasons for reason in trade_prediction_contract_reject_reasons)
                    or any(reason in derived_gap_reasons for reason in trade_prediction_contract_reject_reasons)
                )
            )
        if trade_prediction_contract_observation_gap:
            diagnostic_only = True
            if not execution_readiness_tier or execution_readiness_tier == "formal_runtime_ready":
                execution_readiness_tier = "observe_diagnostic_only"
        trade_prediction_ready = (
            trade_prediction_contract_status == "ready"
            and bool(trade_prediction_contract_hash)
            and bool(trade_prediction_contract)
        )
        evidence_hard_fail_reasons = [
            str(item or "").strip().lower()
            for item in list(dict(payload.get("evidence_alignment_audit") or {}).get("hard_fail_reasons") or [])
            if str(item or "").strip()
        ]
        if trade_prediction_ready:
            evidence_hard_fail_reasons = [
                reason
                for reason in evidence_hard_fail_reasons
                if "prediction_contract_conflict_resolution_rule_missing" not in reason
            ]
        semantic_hard_fail = bool(evidence_hard_fail_reasons)
        quality_passed = bool(normalized_gate.get("passed"))
        # === DEV-V1 P0: D 级硬否决 toggle 化 ===
        # 当 STRATEGY_FACTORY_OBSERVE_D_GRADE_ENABLED=1 时,D 级 + Gate passed 候选
        # 可以走 observe lane (paper micro budget tier 自动生效);
        # formal_track_blockers 中已有的 strict_incubation_pass 仍挡住 D 级升 formal,
        # formal 严格性零变化。
        allow_d_grade_observe = _observe_d_grade_enabled()
        # === INVERT-DESIGN P1 改动A: Layer 1 宽进准入 ===
        # 当 STRATEGY_FACTORY_WIDE_INTAKE_OBSERVE_ENABLED=1 时,放开"必须 Gate-3 passed"
        # 这一前置。结构合法(类型已注册 + runtime 字段齐 + 无 semantic hard fail)的候选,
        # 即使 quality_passed=False,也判 observe-eligible,走零资本 paper 观察。
        # 此开关只放开 observe,不改 formal(下方 formal_track_blockers 仍要求 strict pass)。
        incubation_budget = dict(payload.get("incubation_budget") or {})
        params = dict(payload.get("params") or {})
        if not incubation_budget:
            incubation_budget = dict(params.get("incubation_budget") or {})
        incubation_budget_track = str(incubation_budget.get("track") or "").strip().lower()
        observe_intake_requested = bool(
            candidate_contract_value(payload, "observe_first_intake")
            or params.get("observe_first_intake")
            or incubation_budget.get("observe_first_intake")
            or incubation_budget_track == "observe_incubation"
        )
        wide_intake_observe = _wide_intake_observe_enabled() or observe_intake_requested
        gate_reason_values: list[str] = []
        for key in (
            "hard_fail_reasons",
            "admission_block_reasons",
            "reason_codes",
            "reasons",
        ):
            raw_values = normalized_gate.get(key)
            if isinstance(raw_values, (list, tuple, set)):
                gate_reason_values.extend(
                    str(item or "").strip().lower() for item in raw_values if str(item or "").strip()
                )
            elif raw_values not in _EMPTY_CONTRACT_VALUES:
                gate_reason_values.append(str(raw_values or "").strip().lower())
        gate_reason_values = list(dict.fromkeys(gate_reason_values))
        audit_only_fragments = (
            "insufficient_statistical_evidence",
            "missing_statistical_metrics",
            "missing_wf_ic_ir",
            "missing_pkf_ic",
            "missing_bootstrap_ci_lower",
            "missing_param_sensitivity",
            "weak_wf_ic_ir",
            "weak_pkf_ic",
            "weak_bootstrap_ci_lower",
            "weak_param_sensitivity",
            "walk_forward_ic_ir",
            "purged_kfold_ic",
            "bootstrap_ci_lower",
            "param_sensitivity",
            "period_robustness",
            "trade_count",
            "factory_policy_backtest_trade_count",
            "win_rate",
            "profit_factor",
            "expectancy",
            "out_of_sample_profit_factor",
        )
        hard_fail_fragments = (
            "non_tradable_index_target",
            "trade_prediction_contract_not_ready",
            "missing_runtime_contract",
            "runtime_contract_missing",
            "semantic_hard_fail",
            "final_strategy_missing_semantic_contract",
            "prediction_contract_claim_missing_evidence_ids",
            "prediction_contract_conflict_resolution_rule_missing",
            "trade_plan_node_missing_claim_ids",
            "dsl_entry_not_mapped_to_trade_plan",
            "dsl_exit_not_mapped_to_trade_plan",
            "semantic_contract_contradiction_detected",
            "proxy_only_event_evidence_not_allowed",
            "dsl_contains_unsupported_rules",
            "lagging_entry_without_lead_evidence",
            "temporal_coherence_audit_failed",
            "ambiguous_regime_condition_not_allowed",
            "lookahead",
            "leakage",
            "live_trading",
            "broker_write",
            "precompile_reject",
            "generator_hard_reject",
            "not_executable",
            "non_executable",
        )
        pre_observe_hard_reasons = [
            reason
            for reason in gate_reason_values
            if any(fragment in reason for fragment in hard_fail_fragments)
            and not any(fragment in reason for fragment in audit_only_fragments)
        ]
        index_targets = _non_tradable_index_target_codes(payload)
        if index_targets:
            pre_observe_hard_reasons.append("non_tradable_index_target")
        if trade_prediction_ready:
            pre_observe_hard_reasons = [
                reason
                for reason in pre_observe_hard_reasons
                if "prediction_contract_conflict_resolution_rule_missing" not in reason
            ]
        if not trade_prediction_ready and not trade_prediction_contract_observation_gap:
            pre_observe_hard_reasons.append("trade_prediction_contract_not_ready")
        pre_observe_hard_reasons = list(dict.fromkeys(pre_observe_hard_reasons))
        semantic_hard_fail = bool(semantic_hard_fail or pre_observe_hard_reasons)
        structurally_valid = strategy_type_registered and not missing_runtime_fields and not semantic_hard_fail
        runtime_bootstrap_eligible = (
            quality_passed
            and (allow_d_grade_observe or validation_grade != "D")
            and strategy_type_registered
            and not missing_runtime_fields
            and not semantic_hard_fail
        )
        # 宽进:Gate-3 未过但结构合法 → 仍可进 observe。
        wide_intake_admitted = bool(wide_intake_observe and not runtime_bootstrap_eligible and structurally_valid)
        if wide_intake_admitted:
            runtime_bootstrap_eligible = True
        if runtime_bootstrap_eligible:
            # === DEV-V1 P0: D 级走 observe 时使用专用 reason ===
            if wide_intake_admitted:
                runtime_bootstrap_reason = "wide_intake_observe_gate3_not_required"
            elif validation_grade == "D":
                runtime_bootstrap_reason = "d_grade_observe_only_micro_budget"
            elif execution_semantic_gap:
                runtime_bootstrap_reason = "execution_semantic_gap_observe_only"
            elif proxy_runtime_used:
                runtime_bootstrap_reason = "proxy_runtime_observe_only"
            elif diagnostic_only:
                runtime_bootstrap_reason = "diagnostic_only_observe"
            else:
                runtime_bootstrap_reason = "quality_passed_non_d_candidate_with_complete_runtime_contract"
        elif not strategy_type_registered:
            runtime_bootstrap_reason = "strategy_type_not_registered"
        elif missing_runtime_fields:
            runtime_bootstrap_reason = f"missing_runtime_contract:{','.join(missing_runtime_fields)}"
        elif semantic_hard_fail:
            runtime_bootstrap_reason = str((pre_observe_hard_reasons or ["semantic_hard_fail"])[0])
        elif not quality_passed:
            runtime_bootstrap_reason = "quality_gate_failed"
        elif validation_grade == "D":
            # 仅在 toggle OFF 且 D 级 + Gate passed 时走到此分支
            runtime_bootstrap_reason = "validation_grade_d_not_allowed_for_runtime"
        else:
            runtime_bootstrap_reason = "runtime_bootstrap_blocked"
        budget_tier = None
        if runtime_bootstrap_eligible:
            budget_tier = (
                "micro"
                if wide_intake_admitted or execution_semantic_gap or proxy_runtime_used or diagnostic_only
                else "standard"
                if _validation_grade_at_least(validation_grade, "A")
                else "micro"
            )
        return {
            "runtime_bootstrap_eligible": runtime_bootstrap_eligible,
            "runtime_bootstrap_reason": runtime_bootstrap_reason,
            "runtime_bootstrap_budget_tier": budget_tier,
            "wide_intake_admitted": wide_intake_admitted,
            "runtime_playbook_present": runtime_playbook_present,
            "runtime_contract_missing_fields": missing_runtime_fields,
            "observe_intake_requested": observe_intake_requested,
            "pre_observe_hard_reject_reasons": pre_observe_hard_reasons,
            "trade_prediction_contract_status": trade_prediction_contract_status or "missing",
            "trade_prediction_contract_hash": trade_prediction_contract_hash or None,
            "trade_prediction_contract_observation_gap": trade_prediction_contract_observation_gap,
            "strategy_type_registered": strategy_type_registered,
            "execution_semantic_mode": execution_semantic_mode,
            "execution_semantic_gap": execution_semantic_gap,
            "execution_semantic_gap_reasons": execution_semantic_gap_reasons,
            "dsl_required": dsl_required,
            "dsl_compiled": dsl_compiled,
            "semantic_runtime_match": semantic_runtime_match,
            "runtime_family_data_source": runtime_family_data_source,
            "proxy_runtime_used": proxy_runtime_used,
            "diagnostic_only": diagnostic_only,
            "execution_readiness_tier": execution_readiness_tier,
            "semantic_contract_missing_fields": semantic_contract_missing_fields,
        }

    @classmethod
    def _apply_runtime_bootstrap_contract(
        cls,
        candidate: Optional[dict[str, Any]],
        *,
        submission_lane: str,
        runtime_bootstrap_eligible: bool,
        runtime_bootstrap_budget_tier: Optional[str],
    ) -> dict[str, Any]:
        payload = cls._ensure_runtime_playbook(candidate)
        if (
            str(submission_lane or "").strip().lower() != "observe_incubation"
            or not runtime_bootstrap_eligible
            or runtime_bootstrap_budget_tier not in {"standard", "micro"}
        ):
            return payload
        playbook = dict(payload.get("runtime_playbook") or {})
        entry_policy = dict(playbook.get("entry_policy") or {})
        position_policy = dict(playbook.get("position_policy") or {})
        entry_policy["order_style"] = "marketable_limit"
        if runtime_bootstrap_budget_tier == "standard":
            position_policy["base_budget_pct"] = 0.06
            position_policy["max_concurrent_positions"] = 2
        else:
            position_policy["base_budget_pct"] = 0.03
            position_policy["max_concurrent_positions"] = 1
        playbook["entry_policy"] = entry_policy
        playbook["position_policy"] = position_policy
        params = dict(payload.get("params") or {})
        params["runtime_playbook"] = dict(playbook)
        payload["params"] = params
        payload["runtime_playbook"] = dict(playbook)
        return payload

    @classmethod
    def _should_bootstrap_observe_candidate(
        cls,
        gate: Optional[dict[str, Any]],
        *,
        incubation_budget_track: str,
    ) -> bool:
        normalized_gate = dict(gate or {})
        track = str(incubation_budget_track or "").strip().lower()
        if track not in {"", "deferred_budget_queue", "deferred_submission"}:
            return False
        if not bool(normalized_gate.get("passed")):
            return False
        if bool(normalized_gate.get("live_candidate_ready")):
            return False
        if bool(normalized_gate.get("research_only_due_to_trade_audit_gap")):
            return False
        if not bool(normalized_gate.get("research_candidate_ready")):
            return False
        if not bool(normalized_gate.get("strict_incubation_ready")):
            return False
        if str(normalized_gate.get("incubation_pass_mode") or "").strip().lower() != "strict":
            return False
        if bool(normalized_gate.get("provisional_pass")):
            return False
        validation_grade = cls._normalized_validation_grade(normalized_gate)
        return _validation_grade_at_least(validation_grade, "A")

    @classmethod
    def _allow_observe_trade_audit_bootstrap(
        cls,
        gate: Optional[dict[str, Any]],
        *,
        incubation_budget_track: str,
    ) -> bool:
        normalized_gate = dict(gate or {})
        if str(incubation_budget_track or "").strip().lower() != "observe_incubation":
            return False
        if not bool(normalized_gate.get("passed")):
            return False
        if not bool(normalized_gate.get("research_candidate_ready")):
            return False
        if bool(normalized_gate.get("live_candidate_ready")):
            return False
        validation_grade = cls._normalized_validation_grade(normalized_gate)
        return validation_grade != "D"

    @classmethod
    def _resolve_submission_action_plan(
        cls,
        gate: dict,
        *,
        candidate: Optional[dict[str, Any]] = None,
        refresh_existing: bool,
        existing_status: str,
        incubation_budget_track: str,
        read_only: bool = False,
    ) -> dict[str, Any]:
        return SubmissionAdmissionAuthority.resolve(
            gate,
            candidate=candidate,
            refresh_existing=refresh_existing,
            existing_status=existing_status,
            incubation_budget_track=incubation_budget_track,
            runtime_bootstrap_resolver=cls._runtime_bootstrap_context,
            read_only=read_only,
        )

    @classmethod
    def _resolve_submission_lane(
        cls,
        gate: dict,
        *,
        candidate: Optional[dict[str, Any]] = None,
        refresh_existing: bool,
        existing_status: str,
        incubation_budget_track: str,
    ) -> tuple[str, str]:
        plan = cls._resolve_submission_action_plan(
            gate,
            candidate=candidate,
            refresh_existing=refresh_existing,
            existing_status=existing_status,
            incubation_budget_track=incubation_budget_track,
        )
        return str(plan.get("submission_lane") or "deferred_submission"), str(
            plan.get("final_status") or "submitted"
        )

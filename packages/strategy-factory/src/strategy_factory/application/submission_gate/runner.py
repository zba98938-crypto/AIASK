"""Evaluate Gate 3 for both the manager and the strategy factory."""

from __future__ import annotations

import logging
from typing import Any, Dict

from ...contracts.candidate_contract import apply_resolved_candidate_envelope
from ...infrastructure.analytics import get_strategy_registry
from ..quality_reporting import (
    maybe_grant_provisional_incubation,
    normalize_quality_gate_result,
)
from .adjustment import _build_multiple_testing_registry, resolve_attempt_adjustment
from .admission import _attach_admission_evaluations
from .correction import (
    _build_family_returns_from_klines,
    _inject_run_correction_metrics,
)
from .measures import _run_statistical_gate
from .normalize import (
    _materialize_backtest_metrics_contract,
    _normalize_text,
    _resolve_semantic_runtime_context,
)
from .policy import _TRADE_PRIMARY_PROFILES
from .profiles import _resolve_validation_profile
from .statistical import (
    _merge_text_items,
    _merge_trade_primary_gate,
    _supplemental_statistical_binding_mode,
    _with_gate_protocol,
)
from .trade import (
    _evaluate_trade_profile,
    _has_trade_validation_audit,
    _trade_validation_audit_mode,
)

logger = logging.getLogger(__name__)


async def run_submission_quality_gate(
    db,
    strategy: dict,
    *,
    validation_report: dict | None = None,
    risk_report: dict | None = None,
    backtest_metrics: dict | None = None,
    incubation_budget_track: str | None = None,
    submission_lane: str | None = None,
) -> Dict[str, Any]:
    """Run the submission-stage quality gate and return the final authority result."""
    try:
        strategy = apply_resolved_candidate_envelope(strategy)
        materialized_backtest_metrics = _materialize_backtest_metrics_contract(backtest_metrics)
        backtest_metrics_contract_status = (
            _normalize_text(materialized_backtest_metrics.get("backtest_metrics_contract_status")) or "missing"
        )
        try:
            from strategy_factory.application.research.statistical_robustness import (
                enrich_validation_report_with_robustness_derivations,
            )

            validation_report = enrich_validation_report_with_robustness_derivations(
                validation_report,
                backtest_metrics=materialized_backtest_metrics,
            )
        except Exception:
            # The submission gate then evaluates a validation report without the
            # robustness derivations it would otherwise carry. That is a weaker
            # report, and until now nothing in the output said so.
            logger.warning(
                "Submission gate could not enrich the validation report with robustness "
                "derivations for strategy %s; the report is evaluated without them",
                (strategy or {}).get("strategy_id") or (strategy or {}).get("id") or "unknown",
                exc_info=True,
            )
        profile = _resolve_validation_profile(strategy)
        profile_name = str(profile.get("profile") or "").strip().lower()
        strategy_type = str(strategy.get("strategy_type", "") or "").strip().lower()
        strategy_registry = get_strategy_registry()
        klass = strategy_registry.get(strategy_type) if strategy_type else None
        if klass is None:
            return normalize_quality_gate_result(
                {
                    "passed": False,
                    "reason": f"Strategy type not in registry: {strategy_type}",
                    "attempt_adjustment": resolve_attempt_adjustment(strategy),
                }
            )

        normalized: dict[str, Any]
        if profile_name == "factor_rank_validation":
            statistical_gate = await _run_statistical_gate(
                db,
                strategy,
                profile=profile,
                klass=klass,
                backtest_metrics=materialized_backtest_metrics,
                validation_report=validation_report,
            )
            normalized = _with_gate_protocol(
                statistical_gate,
                "factor_rank_validation:statistical_primary",
            )
        elif profile_name in _TRADE_PRIMARY_PROFILES:
            if _has_trade_validation_audit(materialized_backtest_metrics):
                trade_gate = _with_gate_protocol(
                    _evaluate_trade_profile(strategy, profile, materialized_backtest_metrics, risk_report),
                    f"{profile_name}:trade_primary",
                )
                supplemental_gate: dict[str, Any]
                try:
                    supplemental_gate = await _run_statistical_gate(
                        db,
                        strategy,
                        profile=profile,
                        klass=klass,
                        backtest_metrics=materialized_backtest_metrics,
                        validation_report=validation_report,
                    )
                except Exception as exc:
                    supplemental_gate = normalize_quality_gate_result(
                        {
                            "passed": False,
                            "reason": f"Supplemental statistical gate error: {exc}",
                            "warnings": [f"supplemental_statistical_gate_error:{type(exc).__name__}"],
                        }
                    )
                normalized = _merge_trade_primary_gate(
                    trade_gate,
                    supplemental_gate,
                    binding_mode=_supplemental_statistical_binding_mode(
                        incubation_budget_track=incubation_budget_track,
                        submission_lane=submission_lane,
                    ),
                )
            else:
                audit_mode = _trade_validation_audit_mode(
                    incubation_budget_track=incubation_budget_track,
                    submission_lane=submission_lane,
                )
                if audit_mode == "hard_fail":
                    hard_fail_reasons = [f"{profile_name}:trade_validation_audit_missing"]
                    if backtest_metrics_contract_status == "missing":
                        hard_fail_reasons.append("missing_backtest_metrics_contract")
                    normalized = normalize_quality_gate_result(
                        {
                            "passed": False,
                            "gate_protocol": f"{profile_name}:hard_fail_missing_trade_audit",
                            "reasons": hard_fail_reasons,
                            "trade_validation_audit_missing": True,
                            "trade_validation_audit_mode": audit_mode,
                            "backtest_metrics_contract_status": backtest_metrics_contract_status,
                        }
                    )
                else:
                    statistical_gate = await _run_statistical_gate(
                        db,
                        strategy,
                        profile=profile,
                        klass=klass,
                        backtest_metrics=materialized_backtest_metrics,
                        validation_report=validation_report,
                    )
                    warnings = _merge_text_items(
                        statistical_gate.get("warnings"),
                        _merge_text_items(
                            [f"{profile_name}:trade_validation_audit_missing"],
                            ["missing_backtest_metrics_contract"]
                            if backtest_metrics_contract_status == "missing"
                            else [],
                        ),
                    )
                    normalized = normalize_quality_gate_result(
                        {
                            **statistical_gate,
                            "gate_protocol": f"{profile_name}:statistical_fallback_research_only",
                            "warnings": warnings,
                            "trade_validation_audit_missing": True,
                            "trade_validation_audit_mode": audit_mode,
                            "research_only_due_to_trade_audit_gap": True,
                            "backtest_metrics_contract_status": backtest_metrics_contract_status,
                        }
                    )
        else:
            statistical_gate = await _run_statistical_gate(
                db,
                strategy,
                profile=profile,
                klass=klass,
                backtest_metrics=materialized_backtest_metrics,
                validation_report=validation_report,
            )
            warnings = list(statistical_gate.get("warnings") or [])
            protocol = f"{profile_name or 'unknown'}:statistical_fallback"
            if profile_name in _TRADE_PRIMARY_PROFILES:
                warnings = _merge_text_items(
                    warnings,
                    [f"{profile_name}:trade_validation_audit_missing"],
                )
            normalized = normalize_quality_gate_result(
                {
                    **statistical_gate,
                    "gate_protocol": protocol,
                    "warnings": warnings,
                }
            )
        normalized = maybe_grant_provisional_incubation(
            strategy,
            normalized,
            validation_report=validation_report,
            risk_report=risk_report,
            backtest_metrics=materialized_backtest_metrics,
        )
        normalized = normalize_quality_gate_result(
            {
                **normalized,
                "backtest_metrics_contract_status": backtest_metrics_contract_status,
                "attempt_adjustment": resolve_attempt_adjustment(strategy, gate=normalized),
                "cohort_effective_trials": float(
                    normalized.get("deflated_sharpe_effective_trials")
                    or normalized.get("cohort_effective_trials")
                    or dict(normalized.get("attempt_adjustment") or {}).get("cohort_effective_trials")
                    or 0.0
                ),
                "multiple_testing_registry": _build_multiple_testing_registry(
                    strategy,
                    profile,
                    normalized,
                ),
            }
        )
        # === DEV-V1 V5-PR-1: 接入 _estimate_run_correction_metrics ===
        # 计算 deflated_sharpe_ratio / pbo / RC / SPA pvalue 并合并到 normalized,
        # 让下游 _derive_trade_aware_validation_grade 的 evidence_score 公式能用上多重检验调整指标。
        # 任何提取/计算失败软降级,不打断主流程。
        #
        # family_returns 合成 (打通 PBO/RC/SPA):用真实 K 线 + 真实 signal 生成器对策略参数
        # 做 ±20% 扰动,生成同族变体的逐期收益矩阵 (CSCV/RC/SPA 检测参数过拟合的合法比较族)。
        # 取不到真实 K 线时保持 None,PBO/RC/SPA 诚实地维持 missing,绝不用噪声兜底造假。
        family_returns_fallback = await _build_family_returns_from_klines(
            db,
            strategy,
            klass,
        )
        run_correction_fields = _inject_run_correction_metrics(
            strategy,
            profile,
            normalized,
            validation_report=validation_report,
            backtest_metrics=materialized_backtest_metrics,
            family_returns_fallback=family_returns_fallback,
        )
        if run_correction_fields:
            normalized = normalize_quality_gate_result(
                {
                    **normalized,
                    **run_correction_fields,
                }
            )
        semantic_runtime_context = _resolve_semantic_runtime_context(strategy, gate=normalized)
        normalized = normalize_quality_gate_result(
            {
                **normalized,
                **semantic_runtime_context,
            }
        )
        if str(semantic_runtime_context.get("trade_prediction_contract_status") or "").strip().lower() != "ready":
            contract_reasons = _merge_text_items(
                ["trade_prediction_contract_not_ready"],
                list(semantic_runtime_context.get("trade_prediction_contract_reject_reasons") or []),
            )
            if bool(semantic_runtime_context.get("trade_prediction_contract_observation_gap")):
                normalized = normalize_quality_gate_result(
                    {
                        **normalized,
                        "diagnostic_only": True,
                        "review_mode": "incubation_only",
                        "warnings": _merge_text_items(normalized.get("warnings"), contract_reasons),
                        "trade_prediction_contract_observation_gap": True,
                    }
                )
            else:
                normalized = normalize_quality_gate_result(
                    {
                        **normalized,
                        "passed": False,
                        "passed_strict": False,
                        "provisional_pass": False,
                        "reasons": _merge_text_items(normalized.get("reasons"), contract_reasons),
                        "hard_fail_reasons": _merge_text_items(
                            normalized.get("hard_fail_reasons"), contract_reasons
                        ),
                    }
                )
        return _attach_admission_evaluations(
            strategy,
            profile,
            normalized,
            risk_report=risk_report,
            validation_report=validation_report,
            backtest_metrics=materialized_backtest_metrics,
        )
    except Exception as e:
        return normalize_quality_gate_result(
            {
                "passed": False,
                "reason": str(e),
                "attempt_adjustment": resolve_attempt_adjustment(strategy),
            }
        )

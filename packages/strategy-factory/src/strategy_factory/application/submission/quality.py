"""Assessment and admission plans for a single candidate."""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from ...contracts.factory import RiskGateway, ValidationGateway
from ...contracts.submission import SubmissionContext, SubmissionDecision
from ..services.admission_authority import SubmissionAdmissionAuthority
from .diagnostics import DiagnosticAdmission
from .evidence import _enrich_quality_report_v2
from .identity import CandidateIdentity
from .plan import AdmissionPlan
from .policy import SubmissionPolicy
from .semantics import _apply_semantic_contract_gate, _semantic_contract_feature_enabled

logger = logging.getLogger(__name__)


class SubmissionQuality:
    """Compute assessments, then obtain an admission decision before any writes."""

    def __init__(self, *, validation: ValidationGateway, risk: RiskGateway, gate_runner: Callable):
        self.validation = validation
        self.risk = risk
        self.gate_runner = gate_runner

    @classmethod
    def _factor_pool_summary_float(cls, *values: Any) -> Optional[float]:
        for value in values:
            if value in (None, "", [], {}):
                continue
            try:
                numeric = float(value)
            except (TypeError, ValueError) as _swallowed:
                logger.warning("Invalid factor-pool measurement (%s): %s", type(_swallowed).__name__, _swallowed)
                continue
            if numeric == numeric and numeric not in (float("inf"), float("-inf")):
                return float(numeric)
        return None

    @classmethod
    def _factor_pool_summary_blocks_submission(cls, summary: dict[str, Any]) -> bool:
        shelf_decision = dict(summary.get("qc_shelf_decision") or {})
        decision = str(shelf_decision.get("decision") or "").strip().lower()
        if decision not in {"retire", "quarantine", "reject"}:
            return False
        if bool(summary.get("qc_autoshelf_applied")):
            return True
        labels = summary.get("qc_labels")
        if not isinstance(labels, dict):
            return True
        availability_keys = {
            "oos_available",
            "layered_available",
            "robustness_available",
            "multiple_testing_available",
        }
        if any(key in labels for key in availability_keys):
            return any(bool(labels.get(key)) for key in availability_keys)
        numeric_keys = (
            "rank_ic_ir",
            "bootstrap_ci_lower",
            "monotonicity",
            "long_short_return",
            "window_stability",
            "param_sensitivity",
            "dsr",
            "pbo",
        )
        all_zero = True
        for key in numeric_keys:
            value = cls._factor_pool_summary_float(labels.get(key))
            if value is not None and abs(value) > 1e-12:
                all_zero = False
                break
        unknown_oos = not bool(labels.get("oos_pass")) and str(labels.get("oos_grade") or "").strip().lower() in {
            "",
            "unknown",
        }
        return not (all_zero and unknown_oos)

    @classmethod
    def _factor_pool_validation_report_from_params(
        cls,
        params: dict[str, Any],
        candidate: dict[str, Any],
        base_report: Optional[dict[str, Any]],
    ) -> Optional[dict[str, Any]]:
        summary = dict((params or {}).get("factor_pool_validation_summary") or {})
        if not summary or cls._factor_pool_summary_blocks_submission(summary):
            return base_report

        metrics = dict(summary.get("metrics") or {})
        evidence = dict(summary.get("evidence_summary") or {})
        quick = dict(summary.get("quick_evidence") or {})
        quick_evidence = dict(quick.get("evidence_summary") or {})
        rating = dict(summary.get("rating") or {})
        quality_evidence = dict(rating.get("quality_evidence") or {})
        quality_summary = dict(quality_evidence.get("summary") or {})
        governance = dict(rating.get("governance") or {})
        governance_raw = dict(governance.get("raw_metrics") or {})
        persisted = dict(summary.get("persisted_outputs") or {})
        avg_stability_ratio = cls._factor_pool_summary_float(governance_raw.get("avg_stability_ratio"))
        avg_degradation = cls._factor_pool_summary_float(governance_raw.get("avg_degradation"))

        quality_status = str(summary.get("quality_status") or "").strip().lower()
        recommendation = str(rating.get("recommendation") or "").strip().lower()
        if quality_status not in {"promoted", "active"} and recommendation != "promote":
            return base_report

        rank_ic_mean = cls._factor_pool_summary_float(
            metrics.get("rank_ic_mean"),
            evidence.get("rank_ic_mean"),
            quality_summary.get("rank_ic_mean"),
            quick.get("rank_ic_mean"),
            quick_evidence.get("rank_ic_mean"),
        )
        rank_ic_ir = cls._factor_pool_summary_float(
            metrics.get("rank_ic_ir"),
            evidence.get("rank_ic_ir"),
            quality_summary.get("rank_ic_ir"),
            quick.get("rank_ic_ir"),
            quick_evidence.get("rank_ic_ir"),
        )
        rank_ic_std = cls._factor_pool_summary_float(metrics.get("rank_ic_std"))
        sample_dates = cls._factor_pool_summary_float(
            metrics.get("sample_dates"),
            evidence.get("sample_dates"),
            quality_summary.get("sample_dates"),
            quick.get("sample_dates"),
            quick_evidence.get("sample_dates"),
        )
        bootstrap_ci_lower = cls._factor_pool_summary_float(
            metrics.get("bootstrap_ci_lower"),
            metrics.get("ci_lower"),
            evidence.get("bootstrap_ci_lower"),
            quality_summary.get("bootstrap_ci_lower"),
        )
        if (
            bootstrap_ci_lower is None
            and rank_ic_mean is not None
            and rank_ic_std is not None
            and sample_dates is not None
            and sample_dates > 1
        ):
            bootstrap_ci_lower = rank_ic_mean - 1.96 * (rank_ic_std / (sample_dates**0.5))

        if (
            rank_ic_ir is None
            or rank_ic_mean is None
            or bootstrap_ci_lower is None
            or rank_ic_ir < 0.3
            or rank_ic_mean < 0.02
            or bootstrap_ci_lower < 0.0
        ):
            return base_report

        factor_meta = dict(candidate.get("factor_pool_metadata") or {})
        factor_name = str(
            (params or {}).get("factor_name")
            or factor_meta.get("factor_name")
            or (params or {}).get("factor_pool_factor_id")
            or factor_meta.get("factor_id")
            or candidate.get("strategy_type")
            or "active_factor_pool"
        ).strip()
        # Factor-pool statistics describe the FACTOR on its own cross-section
        # (one IC series shared by every strategy built on it), not this strategy.
        # They used to overwrite walk_forward / purged_kfold / bootstrap_ci /
        # statistical_metrics, so 378/378 incubation admissions carried the same
        # wf_ic_ir=0.5941 while their own validation measured ~0. Keep the
        # strategy's own report as the gate input; attach the factor evidence
        # under a separate key for audit only.
        if base_report is None:
            return None
        report = dict(base_report)
        report["factor_pool_evidence"] = {
            "scope": "factor_level_not_strategy_level",
            "binding": "advisory",
            "factor_name": factor_name,
            "source": "factor_pool_validation_summary",
            "quality_status": quality_status,
            "quality_score": summary.get("quality_score"),
            "sample_dates": int(sample_dates or 0),
            "ic_history_rows": persisted.get("ic_history_rows_total") or persisted.get("ic_history_rows"),
            "rank_ic_mean": round(float(rank_ic_mean), 6),
            "rank_ic_ir": round(float(rank_ic_ir), 6),
            "rank_ic_std": round(float(rank_ic_std), 6) if rank_ic_std is not None else None,
            "bootstrap_ci_lower": round(float(bootstrap_ci_lower), 6),
            "avg_stability_ratio": avg_stability_ratio,
            "avg_degradation": avg_degradation,
            "deflated_sharpe": cls._factor_pool_summary_float(governance_raw.get("deflated_sharpe")),
            "pbo": cls._factor_pool_summary_float(governance_raw.get("pbo")),
            "white_reality_check_p_value": cls._factor_pool_summary_float(
                governance_raw.get("white_reality_check_p_value")
            ),
            "hansen_spa_p_value": cls._factor_pool_summary_float(governance_raw.get("hansen_spa_p_value")),
            "source_candidate_artifact_id": (params or {}).get("source_candidate_artifact_id"),
            "source_validation_artifact_id": (params or {}).get("source_validation_artifact_id"),
        }
        return report

    async def evaluate_reports(self, candidate: dict, db) -> tuple[Optional[dict], Optional[dict]]:
        """先计算验证/风险报告，避免在 Gate-3 前产生持久化副作用。优化：并发执行。"""
        import asyncio as _asyncio

        report_params = CandidateIdentity._candidate_report_params(candidate)

        async def _run_validation():
            try:
                return await self.validation.run_validation_report(
                    candidate["strategy_type"],
                    report_params,
                    db,
                )
            except Exception as exc:
                logger.warning(
                    "StrategySubmitter: validation report failed for %s: %s", candidate.get("strategy_type"), exc
                )
                return None

        async def _run_risk():
            failure_reason = "target_risk_report_missing"
            try:
                report = await self.risk.run_risk_report(
                    candidate["strategy_type"],
                    report_params,
                    db,
                )
                if report is not None:
                    return report
            except Exception as exc:
                logger.warning(
                    "StrategySubmitter: risk report failed for %s: %s", candidate.get("strategy_type"), exc
                )
                failure_reason = "target_risk_report_failed"
            binding = dict(report_params.get("target_risk_contract") or {})
            return {
                "var_percent": None,
                "cvar_percent": None,
                "stress_loss_percent": None,
                "var_measurable": False,
                "stress_measurable": False,
                "var_reason": failure_reason,
                "stress_reason": failure_reason,
                "target_risk_binding": {
                    "contract_version": "target_risk.v1",
                    "status": "missing",
                    "scope": "actual_target_portfolio",
                    "reason": failure_reason,
                    "target_codes": list(binding.get("target_codes") or []),
                    "used_target_codes": [],
                    "allocation_weights": dict(binding.get("allocation_weights") or {}),
                    "tested_object_hash": binding.get("tested_object_hash"),
                },
            }

        validation_report, risk_report = await _asyncio.gather(_run_validation(), _run_risk())
        validation_report = self._factor_pool_validation_report_from_params(
            report_params,
            candidate,
            validation_report,
        )
        try:
            from strategy_factory.application.research.statistical_robustness import (
                enrich_validation_report_with_robustness_derivations,
            )

            candidate_index = int(
                candidate.get("candidate_index") or candidate.get("rank") or candidate.get("priority_rank") or 0
            )
            validation_report = enrich_validation_report_with_robustness_derivations(
                validation_report,
                backtest_metrics=dict(candidate.get("backtest_metrics") or {}),
                candidate_index=candidate_index,
            )
        except Exception as exc:
            logger.warning(
                "StrategySubmitter: validation robustness enrichment failed for %s: %s",
                candidate.get("strategy_type"),
                exc,
            )
        return validation_report, risk_report

    async def assess(self, context: SubmissionContext, db):
        candidate, name, data, metrics = context.candidate, context.name, context.data, context.metrics
        existing_status, refresh_existing = context.existing_status, context.refresh_existing
        gate_a_override, semantic_audit = context.gate_a_override, context.semantic_audit
        validation_report = None
        risk_report = None
        if gate_a_override is None:
            validation_report, risk_report = await self.evaluate_reports(candidate, db)
            gate = await self.gate_runner(
                db,
                {**data, "status": existing_status if refresh_existing else "submitted"},
                validation_report=validation_report,
                risk_report=risk_report,
                backtest_metrics={
                    **dict(metrics or {}),
                    "trade_count": metrics.get("trade_count"),
                    "trades_count": metrics.get("trades_count"),
                },
                incubation_budget_track=str(
                    candidate.get("incubation_budget", {}).get("track") or "formal_incubation"
                ),
            )
        else:
            gate = dict(gate_a_override)
        gate = SubmissionPolicy._apply_factory_submission_policy(
            candidate,
            name=name,
            gate=gate,
            backtest_metrics=metrics,
            refresh_existing=refresh_existing,
        )
        if _semantic_contract_feature_enabled():
            gate = _apply_semantic_contract_gate(gate, semantic_audit)
        return gate, validation_report, risk_report

    @staticmethod
    def _bind_decision(candidate, submission_action, submission_lane, final_status, incubation_budget_track):
        candidate = AdmissionPlan._apply_runtime_bootstrap_contract(
            candidate,
            submission_lane=submission_lane,
            runtime_bootstrap_eligible=bool(submission_action.get("runtime_bootstrap_eligible")),
            runtime_bootstrap_budget_tier=str(submission_action.get("runtime_bootstrap_budget_tier") or "")
            or None,
        )
        planned_submission_lane = str(submission_action.get("planned_submission_lane") or submission_lane)
        planned_final_status = str(submission_action.get("planned_final_status") or final_status)
        candidate_params = dict(candidate.get("params") or {})
        if str(submission_lane or "").strip():
            candidate_params["submission_lane"] = submission_lane
        if planned_submission_lane:
            candidate_params["planned_submission_lane"] = planned_submission_lane
        if str(final_status or "").strip():
            candidate_params["final_status"] = final_status
        if planned_final_status:
            candidate_params["planned_final_status"] = planned_final_status
        candidate_params["formal_track_requested"] = bool(submission_action.get("formal_track_requested"))
        candidate_params["formal_track_auto_corrected"] = bool(
            submission_action.get("formal_track_auto_corrected")
        )
        candidate_params["formal_track_eligible"] = bool(submission_action.get("formal_track_eligible"))
        candidate_params["observe_first_intake_requested"] = bool(
            submission_action.get("observe_first_intake_requested")
        )
        for field_name in (
            "runtime_bootstrap_eligible",
            "runtime_bootstrap_reason",
            "runtime_bootstrap_budget_tier",
            "runtime_playbook_present",
            "runtime_contract_missing_fields",
            "wide_intake_admitted",
            "observe_intake_requested",
            "pre_observe_hard_reject_reasons",
            "strategy_type_registered",
            "formal_track_blockers",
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
        ):
            value = submission_action.get(field_name)
            if value not in (None, "", [], {}):
                candidate_params[field_name] = value
        predicted_incubation_track = (
            str(
                submission_action.get("incubation_budget_track")
                or incubation_budget_track
                or dict(candidate.get("incubation_budget") or {}).get("track")
                or dict(candidate_params.get("incubation_budget") or {}).get("track")
                or ""
            )
            .strip()
            .lower()
        )
        if predicted_incubation_track:
            candidate_params["incubation_budget_track"] = predicted_incubation_track
        candidate = {
            **dict(candidate or {}),
            "params": candidate_params,
        }
        return candidate

    async def resolve(
        self, context: SubmissionContext, db, diagnostics: DiagnosticAdmission
    ) -> SubmissionDecision:
        strategy_id, name = context.strategy_id, context.name
        candidate, snapshot, metrics = context.candidate, context.snapshot, context.metrics
        existing_strategy = context.existing
        existing_status, refresh_existing = context.existing_status, context.refresh_existing
        read_only = context.options.read_only
        gate, validation_report, risk_report = await self.assess(context, db)
        candidate = AdmissionPlan._apply_gate_runtime_context(candidate, gate)
        incubation_budget = dict(candidate.get("incubation_budget") or {})
        incubation_budget_track = str(incubation_budget.get("track") or "").strip().lower()
        if AdmissionPlan._should_bootstrap_observe_candidate(
            gate,
            incubation_budget_track=incubation_budget_track,
        ):
            incubation_budget = {
                **incubation_budget,
                "track": "formal_incubation",
                "auto_promoted_from_track": incubation_budget_track or "deferred_budget_queue",
                "auto_promote_reason": "strict_incubation_ready_deferred_formal",
            }
            incubation_budget.setdefault("budget_tier", "standard")
            candidate_params = dict(candidate.get("params") or {})
            candidate_params["incubation_budget"] = dict(incubation_budget)
            candidate = {
                **dict(candidate or {}),
                "incubation_budget": incubation_budget,
                "params": candidate_params,
            }
        candidate_provenance = CandidateIdentity._candidate_provenance(candidate, existing_strategy)
        incubation_budget = dict(candidate.get("incubation_budget") or {})
        incubation_budget_track = str(incubation_budget.get("track") or "formal_incubation").strip().lower()

        submission_action = AdmissionPlan._resolve_submission_action_plan(
            gate,
            candidate=candidate,
            refresh_existing=refresh_existing,
            existing_status=existing_status,
            incubation_budget_track=incubation_budget_track,
            read_only=read_only,
        )
        candidate, submission_action = await SubmissionAdmissionAuthority.finalize_diagnostics(
            submission_action,
            diagnostics=diagnostics,
            db=db,
            gate=gate,
            candidate=candidate,
            metrics=metrics,
            refresh_existing=refresh_existing,
            read_only=read_only,
        )
        submission_lane = submission_action["submission_lane"]
        final_status = submission_action["final_status"]
        candidate = self._bind_decision(
            candidate,
            submission_action,
            submission_lane,
            final_status,
            incubation_budget_track,
        )
        candidate, data = CandidateIdentity.bind(strategy_id, name, candidate, metrics, existing_strategy)
        quality_report = SubmissionPolicy._build_quality_report(
            strategy_id=strategy_id,
            candidate=candidate,
            snapshot=snapshot,
            backtest_metrics=metrics,
            quality_gate=gate,
            validation_report=validation_report,
            risk_report=risk_report,
            final_status=final_status,
            submission_lane=submission_lane,
        )
        quality_report = _enrich_quality_report_v2(
            quality_report,
            candidate=candidate,
            gate=gate,
            final_status=final_status,
        )
        quality_summary = dict(quality_report.get("summary") or {})
        quality_summary["candidate_contract_hash"] = candidate.get("candidate_contract_hash")
        quality_summary["execution_contract_hash"] = candidate.get("execution_contract_hash")
        quality_summary["tested_object_hash"] = candidate.get("tested_object_hash")
        quality_summary["candidate_identity_signature"] = candidate.get("candidate_identity_signature")
        quality_summary["target_pool_id"] = dict(
            (candidate.get("candidate_contract_snapshot") or {}).get("targeting") or {}
        ).get("target_pool_id")
        quality_summary["lineage_id"] = dict(
            (candidate.get("candidate_contract_snapshot") or {}).get("lineage") or {}
        ).get("lineage_id")
        quality_summary["multiple_testing_registry"] = dict(gate.get("multiple_testing_registry") or {})
        quality_report["summary"] = quality_summary
        quality_report["candidate_contract_hash"] = candidate.get("candidate_contract_hash")
        quality_report["execution_contract_hash"] = candidate.get("execution_contract_hash")
        quality_report["tested_object_hash"] = candidate.get("tested_object_hash")
        quality_report["candidate_identity_signature"] = candidate.get("candidate_identity_signature")
        quality_report["candidate_contract_snapshot"] = dict(candidate.get("candidate_contract_snapshot") or {})
        quality_report["candidate_lineage_contract"] = dict(candidate.get("candidate_lineage_contract") or {})
        quality_report["logic_signature"] = candidate.get("logic_signature")
        quality_report["dsl_signature"] = candidate.get("dsl_signature")
        quality_report["factor_signature"] = candidate.get("factor_signature")
        quality_report["entry_exit_signature"] = candidate.get("entry_exit_signature")
        return SubmissionDecision(
            candidate=candidate,
            data=data,
            gate=gate,
            validation_report=validation_report,
            risk_report=risk_report,
            action=submission_action,
            lane=submission_lane,
            final_status=final_status,
            provenance=candidate_provenance,
            budget=incubation_budget,
            budget_track=incubation_budget_track,
            quality_report=quality_report,
        )

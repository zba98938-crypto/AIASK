"""Generation experiments, lineage and optional evidence, including audit-only submissions."""

from __future__ import annotations

import inspect
import logging
from typing import Optional

from ...contracts.candidate_contract import build_portfolio_candidate_contract
from ...contracts.submission import SubmissionContext, SubmissionDecision
from ...domain.targets import _normalize_research_task_contract, _normalize_target_codes
from ..compact_contracts import (
    compact_event_window_metrics,
    compact_json,
    compact_scalar_metrics,
)
from ..semantic_contract import build_candidate_evidence_records
from ..services.readiness_service import resolve_market_temperature_context
from ..utils import _extract_event_context
from .audit import apply_action_audit
from .evidence import _build_gate3_quality_record_contract
from .identity import CandidateIdentity
from .repository import optional_method
from .semantics import _SEMANTIC_CONTRACT_FIELDS, _semantic_contract_feature_enabled

logger = logging.getLogger(__name__)


class ExperimentRecorder:
    """Record experiments, lineage and evidence without owning lifecycle actions."""

    @classmethod
    async def record_experiment(
        cls,
        db,
        candidate: dict,
        strategy_id: str,
        name: str,
        snapshot: dict,
        gate: dict,
        status: str,
        validation_report: Optional[dict],
        risk_report: Optional[dict],
        quality_report: Optional[dict],
        backtest_metrics: Optional[dict],
        incubation_pipeline: Optional[dict],
    ) -> None:
        """记录策略生成实验（通过/未通过共用）。"""
        experiment_id = candidate.get("experiment_id")
        if not experiment_id or not hasattr(db, "save_strategy_generation_experiment"):
            return

        def _assign_if_present(target: dict, key: str, value) -> None:
            if value not in (None, [], {}, ""):
                target[key] = value

        try:
            existing = (
                await db.get_strategy_generation_experiment(experiment_id)
                if hasattr(db, "get_strategy_generation_experiment")
                else None
            )
            existing = dict(existing or {})
            existing_spec = dict(existing.get("strategy_spec") or {})
            existing_evaluation = dict(existing.get("evaluation") or {})
            existing_result = dict(existing.get("result") or {})
            candidate_provenance = CandidateIdentity._candidate_provenance(candidate)
            quality_payload = compact_json(quality_report or {})
            quality_payload = dict(quality_payload or {}) if isinstance(quality_payload, dict) else {}
            backtest_payload = compact_scalar_metrics(backtest_metrics or {})
            compact_gate = compact_json(gate or {})
            compact_gate = dict(compact_gate or {}) if isinstance(compact_gate, dict) else {}
            event_window_config = dict(
                quality_payload.get("event_window_config") or backtest_payload.get("event_window_config") or {}
            )
            event_window_metrics = compact_event_window_metrics(
                quality_payload.get("event_window_metrics") or backtest_payload.get("event_window_metrics") or {}
            )
            cost_assumptions = dict(
                quality_payload.get("cost_assumptions") or backtest_payload.get("cost_assumptions") or {}
            )
            backtest_assumptions = dict(
                quality_payload.get("backtest_assumptions") or backtest_payload.get("backtest_assumptions") or {}
            )
            execution_reality = dict(quality_payload.get("execution_reality") or {})
            quality_summary = dict(quality_payload.get("summary") or {})

            research_task = _normalize_research_task_contract(
                dict(candidate.get("research_task") or {})
                or dict(existing_spec.get("research_task") or {})
                or dict(existing_evaluation.get("research_task") or {})
            )
            contract_snapshot = dict(candidate.get("candidate_contract_snapshot") or {})
            try:
                contract_snapshot = build_portfolio_candidate_contract(
                    {
                        **dict(candidate or {}),
                        "research_task": research_task,
                    }
                )
            except Exception as exc:
                logger.warning(
                    "StrategySubmitter: rebuild candidate contract snapshot failed for %s: %s",
                    strategy_id,
                    exc,
                )
                if research_task:
                    contract_snapshot = {
                        **contract_snapshot,
                        "research_task": research_task,
                    }
            candidate_lineage_contract = dict(
                candidate.get("candidate_lineage_contract") or contract_snapshot.get("lineage") or {}
            )
            event_context = (
                dict(candidate.get("event_context") or {})
                or _extract_event_context(research_task)
                or dict(existing_spec.get("event_context") or {})
                or dict(existing_evaluation.get("event_context") or {})
            )
            parameters = {
                **dict(existing.get("parameters") or {}),
                **dict(candidate.get("params") or {}),
            }
            _assign_if_present(
                parameters,
                "target_symbols",
                list(candidate.get("target_symbols") or parameters.get("target_symbols") or []),
            )
            _assign_if_present(
                parameters, "stock_pool", dict(candidate.get("stock_pool") or parameters.get("stock_pool") or {})
            )
            _assign_if_present(parameters, "research_task", research_task)
            _assign_if_present(parameters, "event_context", event_context)
            _assign_if_present(parameters, "candidate_contract_snapshot", contract_snapshot)
            _assign_if_present(parameters, "candidate_lineage_contract", candidate_lineage_contract)
            _assign_if_present(parameters, "candidate_provenance", candidate_provenance)
            _assign_if_present(
                parameters,
                "source_candidate_artifact_id",
                candidate_provenance.get("source_candidate_artifact_id"),
            )
            _assign_if_present(parameters, "candidate_family", candidate_provenance.get("candidate_family"))
            _assign_if_present(parameters, "strategy_profile", candidate_provenance.get("strategy_profile"))
            _assign_if_present(parameters, "candidate_family_id", candidate_provenance.get("candidate_family_id"))
            _assign_if_present(
                parameters, "holding_period_bucket", candidate_provenance.get("holding_period_bucket")
            )
            _assign_if_present(parameters, "alpha_source", candidate_provenance.get("alpha_source"))
            _assign_if_present(parameters, "risk_level", candidate_provenance.get("risk_level"))
            _assign_if_present(parameters, "regime_fit", candidate_provenance.get("regime_fit"))
            _assign_if_present(parameters, "generator_mode", candidate_provenance.get("generator_mode"))
            _assign_if_present(parameters, "direction_bias", candidate_provenance.get("direction_bias"))
            _assign_if_present(
                parameters, "validation_profile_name", candidate_provenance.get("validation_profile")
            )
            _assign_if_present(parameters, "target_symbol_count", candidate_provenance.get("target_symbol_count"))
            _assign_if_present(parameters, "candidate_contract_hash", candidate.get("candidate_contract_hash"))
            _assign_if_present(parameters, "execution_contract_hash", candidate.get("execution_contract_hash"))
            _assign_if_present(parameters, "tested_object_hash", candidate.get("tested_object_hash"))
            _assign_if_present(
                parameters, "candidate_identity_signature", candidate.get("candidate_identity_signature")
            )
            _assign_if_present(parameters, "logic_signature", candidate.get("logic_signature"))
            _assign_if_present(parameters, "dsl_signature", candidate.get("dsl_signature"))
            _assign_if_present(parameters, "factor_signature", candidate.get("factor_signature"))
            _assign_if_present(parameters, "entry_exit_signature", candidate.get("entry_exit_signature"))
            for field_name in _SEMANTIC_CONTRACT_FIELDS:
                _assign_if_present(parameters, field_name, candidate.get(field_name))

            strategy_spec = dict(existing_spec)
            _assign_if_present(strategy_spec, "strategy_type", candidate.get("strategy_type"))
            _assign_if_present(strategy_spec, "name", name)
            _assign_if_present(strategy_spec, "params", candidate.get("params") or existing_spec.get("params"))
            _assign_if_present(
                strategy_spec,
                "target_symbols",
                list(candidate.get("target_symbols") or existing_spec.get("target_symbols") or []),
            )
            _assign_if_present(
                strategy_spec,
                "stock_pool",
                dict(candidate.get("stock_pool") or existing_spec.get("stock_pool") or {}),
            )
            _assign_if_present(
                strategy_spec,
                "selection_logic",
                list(candidate.get("selection_logic") or existing_spec.get("selection_logic") or []),
            )
            _assign_if_present(
                strategy_spec,
                "research_scope",
                dict(candidate.get("research_scope") or existing_spec.get("research_scope") or {}),
            )
            _assign_if_present(strategy_spec, "research_task", research_task)
            _assign_if_present(strategy_spec, "event_context", event_context)
            _assign_if_present(strategy_spec, "candidate_provenance", candidate_provenance)
            _assign_if_present(
                strategy_spec,
                "source_candidate_artifact_id",
                candidate_provenance.get("source_candidate_artifact_id"),
            )
            _assign_if_present(strategy_spec, "candidate_family", candidate_provenance.get("candidate_family"))
            _assign_if_present(strategy_spec, "strategy_profile", candidate_provenance.get("strategy_profile"))
            _assign_if_present(
                strategy_spec, "candidate_family_id", candidate_provenance.get("candidate_family_id")
            )
            _assign_if_present(
                strategy_spec, "holding_period_bucket", candidate_provenance.get("holding_period_bucket")
            )
            _assign_if_present(strategy_spec, "alpha_source", candidate_provenance.get("alpha_source"))
            _assign_if_present(strategy_spec, "risk_level", candidate_provenance.get("risk_level"))
            _assign_if_present(strategy_spec, "regime_fit", candidate_provenance.get("regime_fit"))
            _assign_if_present(strategy_spec, "generator_mode", candidate_provenance.get("generator_mode"))
            _assign_if_present(strategy_spec, "direction_bias", candidate_provenance.get("direction_bias"))
            _assign_if_present(
                strategy_spec, "validation_profile_name", candidate_provenance.get("validation_profile")
            )
            _assign_if_present(
                strategy_spec, "target_symbol_count", candidate_provenance.get("target_symbol_count")
            )
            _assign_if_present(strategy_spec, "candidate_contract_hash", candidate.get("candidate_contract_hash"))
            _assign_if_present(strategy_spec, "execution_contract_hash", candidate.get("execution_contract_hash"))
            _assign_if_present(strategy_spec, "tested_object_hash", candidate.get("tested_object_hash"))
            _assign_if_present(
                strategy_spec, "candidate_identity_signature", candidate.get("candidate_identity_signature")
            )
            _assign_if_present(strategy_spec, "candidate_contract_snapshot", contract_snapshot)
            _assign_if_present(strategy_spec, "candidate_lineage_contract", candidate_lineage_contract)
            _assign_if_present(strategy_spec, "logic_signature", candidate.get("logic_signature"))
            _assign_if_present(strategy_spec, "dsl_signature", candidate.get("dsl_signature"))
            _assign_if_present(strategy_spec, "factor_signature", candidate.get("factor_signature"))
            _assign_if_present(strategy_spec, "entry_exit_signature", candidate.get("entry_exit_signature"))
            for field_name in _SEMANTIC_CONTRACT_FIELDS:
                _assign_if_present(strategy_spec, field_name, candidate.get(field_name))

            evaluation = dict(existing_evaluation)
            _assign_if_present(
                evaluation,
                "generation_reason",
                candidate.get("generation_reason") or existing_evaluation.get("generation_reason"),
            )
            _assign_if_present(
                evaluation, "llm_prompt", candidate.get("llm_prompt") or existing_evaluation.get("llm_prompt")
            )
            _assign_if_present(
                evaluation,
                "llm_response",
                candidate.get("llm_response") or existing_evaluation.get("llm_response"),
            )
            _assign_if_present(
                evaluation,
                "target_symbols",
                list(candidate.get("target_symbols") or strategy_spec.get("target_symbols") or []),
            )
            _assign_if_present(
                evaluation,
                "stock_pool",
                dict(candidate.get("stock_pool") or strategy_spec.get("stock_pool") or {}),
            )
            _assign_if_present(
                evaluation,
                "selection_logic",
                list(candidate.get("selection_logic") or strategy_spec.get("selection_logic") or []),
            )
            _assign_if_present(
                evaluation,
                "research_scope",
                dict(candidate.get("research_scope") or strategy_spec.get("research_scope") or {}),
            )
            _assign_if_present(evaluation, "research_task", research_task)
            _assign_if_present(evaluation, "event_context", event_context)
            _assign_if_present(evaluation, "candidate_provenance", candidate_provenance)
            _assign_if_present(
                evaluation,
                "source_candidate_artifact_id",
                candidate_provenance.get("source_candidate_artifact_id"),
            )
            _assign_if_present(evaluation, "candidate_family", candidate_provenance.get("candidate_family"))
            _assign_if_present(evaluation, "strategy_profile", candidate_provenance.get("strategy_profile"))
            _assign_if_present(evaluation, "candidate_family_id", candidate_provenance.get("candidate_family_id"))
            _assign_if_present(
                evaluation, "holding_period_bucket", candidate_provenance.get("holding_period_bucket")
            )
            _assign_if_present(evaluation, "alpha_source", candidate_provenance.get("alpha_source"))
            _assign_if_present(evaluation, "risk_level", candidate_provenance.get("risk_level"))
            _assign_if_present(evaluation, "regime_fit", candidate_provenance.get("regime_fit"))
            _assign_if_present(evaluation, "generator_mode", candidate_provenance.get("generator_mode"))
            _assign_if_present(evaluation, "direction_bias", candidate_provenance.get("direction_bias"))
            _assign_if_present(
                evaluation, "validation_profile_name", candidate_provenance.get("validation_profile")
            )
            _assign_if_present(evaluation, "target_symbol_count", candidate_provenance.get("target_symbol_count"))
            _assign_if_present(evaluation, "candidate_contract_hash", candidate.get("candidate_contract_hash"))
            _assign_if_present(evaluation, "execution_contract_hash", candidate.get("execution_contract_hash"))
            _assign_if_present(evaluation, "tested_object_hash", candidate.get("tested_object_hash"))
            _assign_if_present(
                evaluation, "candidate_identity_signature", candidate.get("candidate_identity_signature")
            )
            _assign_if_present(evaluation, "candidate_contract_snapshot", contract_snapshot)
            _assign_if_present(evaluation, "candidate_lineage_contract", candidate_lineage_contract)
            _assign_if_present(evaluation, "logic_signature", candidate.get("logic_signature"))
            _assign_if_present(evaluation, "dsl_signature", candidate.get("dsl_signature"))
            _assign_if_present(evaluation, "factor_signature", candidate.get("factor_signature"))
            _assign_if_present(evaluation, "entry_exit_signature", candidate.get("entry_exit_signature"))
            for field_name in _SEMANTIC_CONTRACT_FIELDS:
                _assign_if_present(evaluation, field_name, candidate.get(field_name))
            evaluation["quality_gate"] = compact_gate
            _assign_if_present(evaluation, "quality_gate_summary", compact_gate)
            if validation_report is not None or "validation_report" not in evaluation:
                evaluation["validation_report"] = compact_json(validation_report or {})
            if risk_report is not None or "risk_report" not in evaluation:
                evaluation["risk_report"] = compact_json(risk_report or {})
            _assign_if_present(evaluation, "quality_summary", quality_summary)
            _assign_if_present(evaluation, "backtest_metrics", backtest_payload)
            _assign_if_present(evaluation, "event_window_config", event_window_config)
            _assign_if_present(evaluation, "event_window_metrics", event_window_metrics)
            _assign_if_present(
                evaluation,
                "position_assumption",
                quality_payload.get("position_assumption") or backtest_payload.get("position_assumption"),
            )
            _assign_if_present(evaluation, "cost_assumptions", cost_assumptions)
            _assign_if_present(evaluation, "backtest_assumptions", backtest_assumptions)
            _assign_if_present(evaluation, "execution_reality", execution_reality)
            _assign_if_present(
                evaluation,
                "constraint_check",
                quality_payload.get("constraint_check") or backtest_payload.get("constraint_check"),
            )
            _assign_if_present(evaluation, "admission_stage", gate.get("admission_stage"))
            _assign_if_present(evaluation, "incubation_pass_mode", gate.get("incubation_pass_mode"))
            _assign_if_present(
                evaluation,
                "submission_lane",
                quality_payload.get("submission_lane") or quality_summary.get("submission_lane"),
            )
            evaluation["research_candidate_ready"] = bool(gate.get("research_candidate_ready"))
            evaluation["incubation_candidate_ready"] = bool(gate.get("incubation_candidate_ready"))
            evaluation["live_candidate_ready"] = bool(gate.get("live_candidate_ready"))
            evaluation["direct_trade_candidate"] = bool(
                quality_payload.get("direct_trade_candidate") or quality_summary.get("direct_trade_candidate")
            )
            evaluation["admission_block_reasons"] = list(gate.get("admission_block_reasons") or [])
            evaluation["admission_evaluations"] = compact_json(gate.get("admission_evaluations") or {})

            record_only_status = str(status or "").startswith("gate3_record_")
            experiment_gate3_quality_record = (
                _build_gate3_quality_record_contract(
                    gate=gate,
                    quality_summary=quality_summary,
                    read_only=False,
                    gate3_record_only=True,
                )
                if record_only_status
                else {}
            )
            if experiment_gate3_quality_record:
                evaluation.update(experiment_gate3_quality_record)
                evaluation["record_only_scope"] = "gate3_audit_evidence"
                evaluation["automatic_downstream_action"] = False
            result = dict(existing_result)
            if record_only_status:
                result.update(
                    {
                        "candidate_id": strategy_id,
                        "strategy_id": None,
                        "generated_strategy_id": None,
                        "status": status,
                        "record_only": True,
                        "gate3_record_only": True,
                        **experiment_gate3_quality_record,
                        "record_only_scope": "gate3_audit_evidence",
                        "automatic_downstream_action": False,
                        "strategy_created": False,
                        "lifecycle_action_executed": False,
                    }
                )
            else:
                result.update({"strategy_id": strategy_id, "generated_strategy_id": strategy_id, "status": status})
            _assign_if_present(result, "candidate_provenance", candidate_provenance)
            _assign_if_present(
                result, "source_candidate_artifact_id", candidate_provenance.get("source_candidate_artifact_id")
            )
            _assign_if_present(result, "candidate_family", candidate_provenance.get("candidate_family"))
            _assign_if_present(result, "strategy_profile", candidate_provenance.get("strategy_profile"))
            _assign_if_present(result, "candidate_family_id", candidate_provenance.get("candidate_family_id"))
            _assign_if_present(result, "holding_period_bucket", candidate_provenance.get("holding_period_bucket"))
            _assign_if_present(result, "alpha_source", candidate_provenance.get("alpha_source"))
            _assign_if_present(result, "risk_level", candidate_provenance.get("risk_level"))
            _assign_if_present(result, "regime_fit", candidate_provenance.get("regime_fit"))
            _assign_if_present(result, "generator_mode", candidate_provenance.get("generator_mode"))
            _assign_if_present(result, "direction_bias", candidate_provenance.get("direction_bias"))
            _assign_if_present(result, "validation_profile_name", candidate_provenance.get("validation_profile"))
            _assign_if_present(result, "target_symbol_count", candidate_provenance.get("target_symbol_count"))
            _assign_if_present(result, "candidate_contract_hash", candidate.get("candidate_contract_hash"))
            _assign_if_present(result, "execution_contract_hash", candidate.get("execution_contract_hash"))
            _assign_if_present(result, "tested_object_hash", candidate.get("tested_object_hash"))
            _assign_if_present(
                result, "candidate_identity_signature", candidate.get("candidate_identity_signature")
            )
            _assign_if_present(result, "candidate_contract_snapshot", contract_snapshot)
            _assign_if_present(result, "candidate_lineage_contract", candidate_lineage_contract)
            _assign_if_present(result, "logic_signature", candidate.get("logic_signature"))
            _assign_if_present(result, "dsl_signature", candidate.get("dsl_signature"))
            _assign_if_present(result, "factor_signature", candidate.get("factor_signature"))
            _assign_if_present(result, "entry_exit_signature", candidate.get("entry_exit_signature"))
            for field_name in _SEMANTIC_CONTRACT_FIELDS:
                _assign_if_present(result, field_name, candidate.get(field_name))
            _assign_if_present(result, "quality_summary", quality_summary)
            _assign_if_present(result, "backtest_metrics", backtest_payload)
            _assign_if_present(result, "event_window_config", event_window_config)
            _assign_if_present(result, "event_window_metrics", event_window_metrics)
            _assign_if_present(
                result,
                "position_assumption",
                quality_payload.get("position_assumption") or backtest_payload.get("position_assumption"),
            )
            _assign_if_present(result, "cost_assumptions", cost_assumptions)
            _assign_if_present(result, "backtest_assumptions", backtest_assumptions)
            _assign_if_present(result, "execution_reality", execution_reality)
            _assign_if_present(
                result,
                "constraint_check",
                quality_payload.get("constraint_check") or backtest_payload.get("constraint_check"),
            )
            _assign_if_present(result, "admission_stage", gate.get("admission_stage"))
            _assign_if_present(result, "incubation_pass_mode", gate.get("incubation_pass_mode"))
            _assign_if_present(
                result,
                "submission_lane",
                quality_payload.get("submission_lane") or quality_summary.get("submission_lane"),
            )
            result["research_candidate_ready"] = bool(gate.get("research_candidate_ready"))
            result["incubation_candidate_ready"] = bool(gate.get("incubation_candidate_ready"))
            result["live_candidate_ready"] = bool(gate.get("live_candidate_ready"))
            result["direct_trade_candidate"] = bool(
                quality_payload.get("direct_trade_candidate") or quality_summary.get("direct_trade_candidate")
            )
            result["admission_block_reasons"] = list(gate.get("admission_block_reasons") or [])
            result["admission_evaluations"] = compact_json(gate.get("admission_evaluations") or {})
            if incubation_pipeline:
                evaluation["incubation_pipeline"] = (incubation_pipeline or {}).get("snapshot") or {}
                result["incubation_pipeline"] = (incubation_pipeline or {}).get("snapshot") or {}

            parent_strategy_id = existing.get("parent_strategy_id") or candidate.get("parent_strategy_id")
            experiment_strategy_id = (
                None if record_only_status else existing.get("strategy_id") or parent_strategy_id or strategy_id
            )
            prompt_payload = existing.get("prompt") or (
                str(candidate.get("llm_prompt"))
                if candidate.get("llm_prompt")
                else str(snapshot.get("date") or "")
            )

            await db.save_strategy_generation_experiment(
                {
                    **existing,
                    "experiment_id": experiment_id,
                    "strategy_id": experiment_strategy_id,
                    "parent_strategy_id": parent_strategy_id,
                    "generated_strategy_id": None if record_only_status else strategy_id,
                    "task_run_id": candidate.get("task_run_id") or existing.get("task_run_id"),
                    "source": candidate.get("source") or existing.get("source") or "strategy_factory",
                    "generator_type": candidate.get("generator_type") or existing.get("generator_type") or "rule",
                    "optimizer_type": candidate.get("optimizer_type") or existing.get("optimizer_type"),
                    "status": status,
                    "hypothesis": candidate.get("spawn_reason") or existing.get("hypothesis"),
                    "prompt": prompt_payload,
                    "parameters": parameters,
                    "strategy_spec": strategy_spec,
                    "evaluation": evaluation,
                    "result": result,
                    "parent_experiment_id": existing.get("parent_experiment_id"),
                    "artifact_id": existing.get("artifact_id"),
                }
            )
        except Exception as exc:
            logger.warning("StrategySubmitter: record experiment failed for %s: %s", strategy_id, exc)

    @classmethod
    async def record_gate3_audit_evidence(
        cls,
        db,
        candidate: dict,
        strategy_id: str,
        snapshot: dict,
        gate: dict,
        quality_report: Optional[dict],
        backtest_metrics: Optional[dict],
        *,
        status: str,
        planned_submission_lane: str,
        planned_final_status: str,
    ) -> dict:
        writer = optional_method(db, "save_factory_task_evidence")
        if writer is None:
            return {"gate3_audit_evidence_status": "unsupported"}
        research_task = _normalize_research_task_contract(candidate.get("research_task") or {})
        target_symbols = _normalize_target_codes(candidate.get("target_symbols") or [])
        task_key = str(
            research_task.get("task_key")
            or research_task.get("task_id")
            or candidate.get("task_run_id")
            or candidate.get("experiment_id")
            or strategy_id
        ).strip()
        if not task_key:
            task_key = strategy_id
        quality_summary = dict((quality_report or {}).get("summary") or {})
        gate3_quality_record = _build_gate3_quality_record_contract(
            gate=gate,
            quality_summary=quality_summary,
            read_only=False,
            gate3_record_only=True,
        )
        payload = {
            "task_key": task_key,
            "event_id": research_task.get("event_id"),
            "theme_code": str(research_task.get("theme_code") or "").strip(),
            "symbol": next(iter(target_symbols), None),
            "evidence_type": "gate3_record_only_audit",
            "weight": 1.0 if gate3_quality_record.get("gate3_record_quality_qualified") else 0.0,
            "evidence_payload": {
                "contract_version": "strategy_factory.gate3_record_only_audit.v1",
                "candidate_id": strategy_id,
                "experiment_id": candidate.get("experiment_id"),
                "factory_run_id": candidate.get("factory_run_id") or snapshot.get("factory_run_id"),
                "status": status,
                "passed": bool((gate or {}).get("passed")),
                "validation_grade": gate3_quality_record.get("gate3_record_grade")
                or quality_summary.get("validation_grade"),
                "validation_total_score": quality_summary.get("validation_total_score"),
                **gate3_quality_record,
                "planned_submission_lane": planned_submission_lane,
                "planned_final_status": planned_final_status,
                "submission_lane": "gate3_record_only",
                "strategy_created": False,
                "lifecycle_action_executed": False,
                "quality_report_persisted": False,
                "gate3_audit_evidence_persisted": True,
                "record_only_scope": "gate3_audit_evidence",
                "automatic_downstream_action": False,
                "quality_gate": compact_json(gate or {}),
                "quality_summary": compact_json(dict((quality_report or {}).get("summary") or {})),
                "quality_report": compact_json(quality_report or {}),
                "backtest_metrics": compact_scalar_metrics(backtest_metrics or {}),
            },
        }
        try:
            result = writer(payload)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            logger.warning("StrategySubmitter: record gate3 audit evidence failed for %s: %s", strategy_id, exc)
            return {
                "gate3_audit_evidence_status": "failed",
                "gate3_audit_evidence_error_type": type(exc).__name__,
            }
        # The built-in repository returns the inserted row. A custom provider
        # may also report a refusal or an explicit persistence acknowledgement.
        if not isinstance(result, dict):
            return {"gate3_audit_evidence_status": "unconfirmed"}
        if (
            result.get("error")
            or any(result.get(key) is False for key in ("success", "ok", "persisted"))
            or str(result.get("status") or "").strip().lower() in {"failed", "error", "rejected"}
        ):
            return {"gate3_audit_evidence_status": "failed"}
        if result.get("id") in (None, "") and result.get("persisted") is not True:
            return {"gate3_audit_evidence_status": "unconfirmed"}
        return {
            "gate3_audit_evidence_id": result.get("id"),
            "gate3_audit_evidence_persisted": True,
            "gate3_audit_evidence_status": "persisted",
        }

    @classmethod
    async def _save_strategy_lineage_record(
        cls,
        db,
        *,
        strategy_id: str,
        parent_strategy_id: Optional[str],
        reason: str,
        snapshot: dict,
        candidate: Optional[dict] = None,
    ) -> None:
        save_lineage = optional_method(db, "save_strategy_lineage")
        if save_lineage is None:
            return
        contract_snapshot = dict((candidate or {}).get("candidate_contract_snapshot") or {})
        targeting = dict(contract_snapshot.get("targeting") or {})
        lineage_metadata = {
            "candidate_contract_hash": (candidate or {}).get("candidate_contract_hash"),
            "execution_contract_hash": (candidate or {}).get("execution_contract_hash"),
            "tested_object_hash": (candidate or {}).get("tested_object_hash"),
            "candidate_identity_signature": (candidate or {}).get("candidate_identity_signature"),
            "candidate_contract_snapshot": contract_snapshot,
            "candidate_lineage_contract": dict(
                (candidate or {}).get("candidate_lineage_contract") or contract_snapshot.get("lineage") or {}
            ),
            "logic_signature": (candidate or {}).get("logic_signature"),
            "dsl_signature": (candidate or {}).get("dsl_signature"),
            "factor_signature": (candidate or {}).get("factor_signature"),
            "entry_exit_signature": (candidate or {}).get("entry_exit_signature"),
            "target_pool_id": targeting.get("target_pool_id"),
            "task_signature": dict(contract_snapshot.get("lineage") or {}).get("task_signature"),
            "validation_profile": dict(contract_snapshot.get("validation_profile") or {}),
            "lineage_id": dict(contract_snapshot.get("lineage") or {}).get("lineage_id"),
            "multiple_testing_registry": dict((candidate or {}).get("multiple_testing_registry") or {}),
        }
        accepts_metadata = False
        try:
            signature = inspect.signature(save_lineage)
            params = list(signature.parameters.values())
            accepts_metadata = "metadata" in signature.parameters or any(
                param.kind == inspect.Parameter.VAR_KEYWORD for param in params
            )
        except (TypeError, ValueError):
            accepts_metadata = False
        # PR-S0: 不再把 cycle 全量 snapshot 当 birth_regime 传入，
        # 改为只保留出生时的市场状态（fear_greed / regime / sector / factor 偏好）。
        # 这是 strategy_lineage 表的原始语义。cycle 全量字段（stages /
        # quality_gate / backtest_report / candidate_contract_snapshot 等）
        # 已经在 strategy_factory_runs / strategy_quality_reports / strategies.params
        # 中各有归宿，不需要在 lineage 表里再存一份 130 MB 的副本。
        birth_regime = cls._extract_birth_regime(snapshot)
        result = (
            save_lineage(strategy_id, parent_strategy_id, reason, birth_regime, metadata=lineage_metadata)
            if accepts_metadata
            else save_lineage(strategy_id, parent_strategy_id, reason, birth_regime)
        )
        if inspect.isawaitable(result):
            await result

    @classmethod
    def _extract_birth_regime(cls, snapshot: Optional[dict]) -> dict:
        """PR-S0: 从工厂 cycle snapshot 抽取轻量的"出生市场状态"字典。

        原 strategy_lineage.birth_regime 字段语义是"策略出生时的市场环境快照"，
        预期 ≤ 50 KB。此函数只摘取该语义需要的字段，丢弃 cycle 中的大对象。
        """
        snap = dict(snapshot or {})
        factor_research = dict(snap.get("factor_research") or {})
        factor_summary = dict(factor_research.get("summary") or {})
        market_temperature_context = resolve_market_temperature_context(snap)
        birth_regime = {
            "fg_level": snap.get("fg_level"),
            "fear_greed_index": snap.get("fear_greed_index"),
            "hot_sectors": list(snap.get("hot_sectors") or [])[:8],
            "cold_sectors": list(snap.get("cold_sectors") or [])[:8],
            "active_factors": list(factor_research.get("active_factors") or [])[:6],
            "preferred_strategy_types": list(factor_research.get("preferred_strategy_types") or [])[:6],
            "factor_research_summary": {
                "top_factor_names": list(factor_summary.get("top_factor_names") or [])[:6],
                "degraded": bool(factor_research.get("degraded")),
            },
            "regime_summary": dict(snap.get("regime_summary") or {}),
            "as_of": snap.get("as_of") or snap.get("date"),
            "snapshot_id": snap.get("snapshot_id") or snap.get("trace_id"),
            "factory_run_id": snap.get("factory_run_id"),
        }
        if bool(market_temperature_context.get("available")):
            birth_regime["market_temperature_context"] = {
                "as_of": market_temperature_context.get("as_of"),
                "temperature": market_temperature_context.get("temperature"),
                "state": market_temperature_context.get("state"),
                "quality_status": market_temperature_context.get("quality_status"),
                "readiness_status": market_temperature_context.get("readiness_status"),
                "staleness_days": market_temperature_context.get("staleness_days"),
                "degraded": bool(market_temperature_context.get("degraded")),
                "warnings": list(market_temperature_context.get("warnings") or [])[:8],
                "source_chain": list(market_temperature_context.get("source_chain") or [])[:8],
                "stock_count": market_temperature_context.get("stock_count"),
                "industry_count": market_temperature_context.get("industry_count"),
            }
        return birth_regime

    async def record_new_strategy(
        self, context: SubmissionContext, decision: SubmissionDecision, post_gate: dict, db
    ):
        strategy_id, snapshot = context.strategy_id, context.snapshot
        candidate, final_status = decision.candidate, decision.final_status
        multiple_testing_registry = dict(decision.gate.get("multiple_testing_registry") or {})
        multiple_testing_registry_record_id = None
        try:
            parent_strategy_id = (
                str((candidate.get("dedup_result") or {}).get("parent_strategy_id") or "").strip()
                or str(candidate.get("parent_strategy_id") or "").strip()
                or None
            )
            await self._save_strategy_lineage_record(
                db,
                strategy_id=strategy_id,
                parent_strategy_id=parent_strategy_id,
                reason=str(candidate.get("spawn_reason") or ""),
                snapshot=snapshot,
                candidate={**dict(candidate or {}), "multiple_testing_registry": multiple_testing_registry},
            )
        except Exception as exc:
            logger.warning("StrategySubmitter: save lineage failed for %s: %s", strategy_id, exc)
        if multiple_testing_registry and callable(getattr(db, "save_factory_task_evidence", None)):
            research_task = _normalize_research_task_contract(candidate.get("research_task") or {})
            evidence_payload = {
                "task_key": str(
                    multiple_testing_registry.get("task_key")
                    or multiple_testing_registry.get("registry_key")
                    or multiple_testing_registry.get("task_signature")
                    or strategy_id
                ).strip(),
                "event_id": research_task.get("event_id"),
                "theme_code": str(research_task.get("theme_code") or "").strip(),
                "symbol": next(iter(_normalize_target_codes(candidate.get("target_symbols") or [])), None),
                "evidence_type": "multiple_testing_registry",
                "weight": float((multiple_testing_registry.get("selection_ratio") or 0.0) or 0.0),
                "evidence_payload": {
                    **multiple_testing_registry,
                    "strategy_id": strategy_id,
                    "status": str(post_gate.get("final_status") or final_status),
                },
            }
            try:
                persisted_registry = db.save_factory_task_evidence(evidence_payload)
                if inspect.isawaitable(persisted_registry):
                    persisted_registry = await persisted_registry
                if isinstance(persisted_registry, dict):
                    multiple_testing_registry_record_id = persisted_registry.get("id")
                    multiple_testing_registry = {
                        **multiple_testing_registry,
                        "evidence_record_id": multiple_testing_registry_record_id,
                    }
            except Exception as exc:
                logger.warning(
                    "StrategySubmitter: save multiple-testing registry failed for %s: %s",
                    strategy_id,
                    exc,
                )
        return multiple_testing_registry, multiple_testing_registry_record_id

    async def record_candidate_evidence(self, db, *, candidate, strategy_id):
        if not _semantic_contract_feature_enabled():
            return
        candidate_evidence_rows = build_candidate_evidence_records(
            candidate,
            strategy_id=strategy_id,
        )
        if callable(getattr(db, "save_strategy_candidate_evidence", None)):
            for evidence_payload in candidate_evidence_rows:
                try:
                    persisted_candidate_evidence = db.save_strategy_candidate_evidence(
                        {
                            "id": evidence_payload.get("id"),
                            "candidate_id": evidence_payload.get("candidate_id"),
                            "strategy_id": strategy_id,
                            "candidate_artifact_id": evidence_payload.get("candidate_artifact_id"),
                            "experiment_id": evidence_payload.get("experiment_id"),
                            "evidence_id": evidence_payload.get("evidence_id"),
                            "evidence_type": evidence_payload.get("evidence_type"),
                            "source_type": evidence_payload.get("source_type"),
                            "event_type": evidence_payload.get("event_type"),
                            "target_symbols": evidence_payload.get("target_symbols") or [],
                            "direction": evidence_payload.get("direction"),
                            "horizon_days": evidence_payload.get("horizon_days"),
                            "raw_confidence": evidence_payload.get("raw_confidence"),
                            "calibrated_confidence": evidence_payload.get("calibrated_confidence"),
                            "freshness_ts": evidence_payload.get("freshness_ts"),
                            "proxy_only": evidence_payload.get("proxy_only"),
                            "support_metric": evidence_payload.get("support_metric") or {},
                            "doc_uid": evidence_payload.get("doc_uid"),
                            "headline_label_id": evidence_payload.get("headline_label_id"),
                            "source_task_key": evidence_payload.get("source_task_key")
                            or evidence_payload.get("task_key"),
                            "payload": evidence_payload.get("evidence_payload") or evidence_payload,
                        }
                    )
                    if inspect.isawaitable(persisted_candidate_evidence):
                        await persisted_candidate_evidence
                except Exception as exc:
                    logger.warning(
                        "StrategySubmitter: save candidate evidence failed for %s: %s",
                        strategy_id,
                        exc,
                    )

    async def record_only(
        self,
        db,
        *,
        strategy_id,
        name,
        snapshot,
        candidate,
        gate,
        quality_report,
        validation_report,
        risk_report,
        metrics,
        submission_action,
        submission_lane,
        final_status,
        read_only,
        replay=False,
    ):
        quality_summary = dict(quality_report.get("summary") or {})
        gate3_record_only = True
        gate3_quality_record = _build_gate3_quality_record_contract(
            gate=gate,
            quality_summary=quality_summary,
            read_only=read_only,
            gate3_record_only=gate3_record_only,
        )
        planned_submission_lane = submission_lane
        planned_final_status = final_status
        record_status = "gate3_record_passed" if bool(gate.get("passed")) else "gate3_record_failed"
        record_action = dict(submission_action.get("submission_action") or {})
        record_action.update(
            {
                "type": "gate3_record_only",
                "trigger_reason": "gate3_record_only",
                "next_step": "await_manual_record_review",
                "completed": False,
                "planned_submission_lane": planned_submission_lane,
                "planned_final_status": planned_final_status,
                "record_status": record_status,
                "strategy_created": False,
                "lifecycle_action_executed": False,
            }
        )
        submission_lane = "gate3_record_only"
        final_status = "gate3_recorded"
        post_gate = {
            "submission_lane": submission_lane,
            "final_status": final_status,
            "planned_submission_lane": planned_submission_lane,
            "planned_final_status": planned_final_status,
            "gate3_record_only": True,
            "record_only": True,
            "gate_3_recorded": bool(not read_only),
            "gate3_record_status": record_status,
            **gate3_quality_record,
            "quality_report_record_only": True,
            "quality_report_persisted": False,
            "gate3_audit_evidence_persisted": False,
            "record_only_scope": "gate3_audit_evidence",
            "automatic_downstream_action": False,
            "strategy_created": False,
            "lifecycle_action_executed": False,
            "submission_action": record_action,
            "submission_action_type": "gate3_record_only",
            "submission_action_trigger": "gate3_record_only",
            "submission_action_gaps": list(submission_action.get("submission_action_gaps") or []),
            "submission_action_fallback_conditions": list(
                submission_action.get("submission_action_fallback_conditions") or []
            ),
            "submission_action_next_step": "await_manual_record_review",
            "submission_action_completed": False,
            "admission_decision": submission_action.get("admission_decision"),
            **(
                {}
                if replay
                else {
                    "formal_track_requested": bool(submission_action.get("formal_track_requested")),
                    "formal_track_eligible": bool(submission_action.get("formal_track_eligible")),
                    "formal_track_blockers": list(submission_action.get("formal_track_blockers") or []),
                    "runtime_bootstrap_reason": submission_action.get("runtime_bootstrap_reason"),
                    "wide_intake_admitted": bool(submission_action.get("wide_intake_admitted")),
                }
            ),
        }
        apply_action_audit(
            quality_report,
            final_status=final_status,
            submission_lane=submission_lane,
            submission_audit=post_gate,
        )
        if not read_only:
            await self.record_experiment(
                db,
                candidate,
                strategy_id,
                name,
                snapshot,
                gate,
                record_status,
                validation_report,
                risk_report,
                quality_report,
                metrics,
                None,
            )
            evidence_record = await self.record_gate3_audit_evidence(
                db,
                candidate,
                strategy_id,
                snapshot,
                gate,
                quality_report,
                metrics,
                status=record_status,
                planned_submission_lane=planned_submission_lane,
                planned_final_status=planned_final_status,
            )
            post_gate.update(evidence_record)
        else:
            post_gate["gate3_audit_evidence_status"] = "read_only"
        return post_gate

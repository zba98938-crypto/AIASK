"""Strategy identity, frozen candidate data and evidence provenance."""

from __future__ import annotations

import logging
import re
import time as _time
from typing import Any, Optional
from uuid import uuid4

from aiask_quant_core.strategy_explanation import (
    build_strategy_explanation,
    render_strategy_description,
)

from ...contracts.candidate_contract import (
    apply_resolved_candidate_envelope,
    build_candidate_contract_hash,
    build_candidate_identity_signature,
    build_execution_contract_hash,
    build_portfolio_candidate_contract,
    build_resolved_candidate_envelope,
    build_tested_object_hash,
)
from ...contracts.submission import SubmissionContext, SubmissionExecutionOptions
from ...domain.strategy_profile import infer_candidate_strategy_profile
from ...domain.targets import (
    _build_task_signature,
    _normalize_research_task_contract,
    _normalize_target_codes,
)
from ..research_protocol_contract import (
    adapt_research_validation_contract_for_submission,
    normalize_prediction_trace_id,
)
from ..semantic_contract import (
    audit_candidate_semantic_contract,
    ensure_candidate_semantic_contract,
    synthesize_confidence_contract,
)
from ..utils import _auto_name
from .evidence import _build_gate_a_spec_override
from .plan import AdmissionPlan
from .semantics import (
    _apply_candidate_semantic_contract,
    _semantic_contract_feature_enabled,
)

logger = logging.getLogger(__name__)


class CandidateIdentity:
    """Freeze the same contract for evidence calculation and the final stored candidate."""

    _GENERIC_AI_NAME_PATTERNS = (
        re.compile(
            r"^(?:dsl_rule|ma_cross|momentum|rsi|value_factor|quality_factor|growth_factor|multi_factor|macro_timing|volatility_breakout|event_structure_breakout|gap_fill|mean_reversion_short|sector_rotation|north_capital_track|margin_divergence)策略$",
            re.I,
        ),
        re.compile(r"^(?:strategy|test|demo|sample)[ _-]*\d*$", re.I),
    )

    @staticmethod
    def _candidate_name(candidate: dict, existing_strategy: Optional[dict] = None) -> str:
        existing_strategy = dict(existing_strategy or {})
        explicit_name = str(candidate.get("name") or "").strip()
        # Always prefer auto_name for descriptive naming (includes target stock + style)
        # LLM-generated names like "AI 多因子平衡 V1" are too generic
        auto = _auto_name(candidate["strategy_type"], candidate["params"])
        if existing_strategy.get("name"):
            return str(existing_strategy["name"])
        if auto and auto != f"{candidate['strategy_type']}策略":
            return auto
        return str(explicit_name or auto)

    @staticmethod
    def _candidate_style_tokens(candidate: dict) -> set[str]:
        payload = dict(candidate or {})
        tags = {str(tag).strip().lower() for tag in list(payload.get("tags") or []) if str(tag).strip()}
        tokens = set()
        strategy_type = str(payload.get("strategy_type") or "").strip().lower()
        if strategy_type:
            tokens.add(strategy_type)
        tokens.update(tag for tag in tags if "_" in tag or tag.isalpha())

        if "trend_following" in tags:
            tokens.update({"momentum", "ma_cross"})
        if "mean_reversion" in tags:
            tokens.update({"rsi", "value_factor"})
        if "defensive" in tags:
            tokens.update({"quality_factor", "value_factor"})

        params = dict(payload.get("params") or {})
        dsl = dict(params.get("dsl") or payload.get("dsl") or {})
        for branch in (dsl.get("entry"), dsl.get("exit")):
            if not isinstance(branch, dict):
                continue
            for side in ("all", "any", "not"):
                conditions = branch.get(side)
                if not isinstance(conditions, list):
                    continue
                for cond in conditions:
                    left = dict((cond or {}).get("left") or {})
                    right = dict((cond or {}).get("right") or {})
                    indicators = {
                        str(left.get("indicator") or "").strip().lower(),
                        str(right.get("indicator") or "").strip().lower(),
                    }
                    if "rsi" in indicators:
                        tokens.add("rsi")
                    if indicators & {"sma", "ema"}:
                        op = str((cond or {}).get("op") or "").strip().lower()
                        if op in {"cross_above", "cross_below"}:
                            tokens.add("ma_cross")
        return {token for token in tokens if token}

    @classmethod
    def _is_generic_ai_name(cls, name: str, candidate: dict) -> bool:
        strategy_type = str((candidate or {}).get("strategy_type") or "").strip().lower()
        tags = {str(tag).strip().lower() for tag in list((candidate or {}).get("tags") or []) if str(tag).strip()}
        normalized = str(name or "").strip()
        if not normalized:
            return True
        if strategy_type != "dsl_rule" and not ({"external_llm", "ai_generated"} & tags):
            return False
        lowered = normalized.lower()
        if lowered in {strategy_type, f"{strategy_type}策略", "策略", "dsl_rule策略"}:
            return True
        return any(pattern.match(normalized) for pattern in cls._GENERIC_AI_NAME_PATTERNS)

    @staticmethod
    def _candidate_symbols(candidate: dict) -> list[str]:
        payload = dict(candidate or {})
        params = dict(payload.get("params") or {})
        return _normalize_target_codes(
            [
                payload.get("target_symbols"),
                payload.get("stock_pool"),
                params.get("target_symbols"),
                params.get("stock_pool"),
                (params.get("dsl") or {}).get("metadata"),
            ],
            limit=16,
        )

    @staticmethod
    def _normalize_optional_float(value: Any) -> Optional[float]:
        try:
            if value is None or value == "":
                return None
            return float(value)
        except Exception as _swallowed:
            logger.warning("Unusable optional candidate field (%s): %s", type(_swallowed).__name__, _swallowed)
            return None

    @staticmethod
    def _normalize_optional_int(value: Any) -> Optional[int]:
        try:
            if value is None or value == "":
                return None
            return int(float(value))
        except Exception as _swallowed:
            logger.warning("Unusable optional candidate field (%s): %s", type(_swallowed).__name__, _swallowed)
            return None

    @staticmethod
    def _normalize_string_list(values: Any, *, limit: int = 8) -> list[str]:
        items: list[str] = []
        seen: set[str] = set()
        for item in list(values or []):
            text = str(item or "").strip()
            if not text or text in seen:
                continue
            seen.add(text)
            items.append(text)
            if len(items) >= limit:
                break
        return items

    @staticmethod
    def _normalize_object_dict(value: Any) -> dict[str, Any]:
        return {str(key): item for key, item in dict(value or {}).items() if item not in (None, [], {}, "")}

    @classmethod
    def _candidate_report_params(cls, candidate: Optional[dict]) -> dict[str, Any]:
        payload = apply_resolved_candidate_envelope(candidate)
        params = dict(payload.get("params") or {})

        def _assign_list(key: str, *values: Any) -> None:
            for value in values:
                if isinstance(value, (list, tuple, set)) and value:
                    params[key] = list(value)
                    return

        def _assign_dict(key: str, *values: Any) -> None:
            for value in values:
                if isinstance(value, dict) and value:
                    params[key] = dict(value)
                    return

        _assign_list(
            "target_symbols",
            payload.get("target_symbols"),
            params.get("target_symbols"),
        )
        _assign_dict(
            "stock_pool",
            payload.get("stock_pool"),
            params.get("stock_pool"),
        )
        _assign_dict(
            "research_task",
            payload.get("research_task"),
            params.get("research_task"),
        )
        _assign_dict(
            "event_context",
            payload.get("event_context"),
            params.get("event_context"),
        )
        _assign_dict(
            "holding_horizon",
            payload.get("holding_horizon"),
            params.get("holding_horizon"),
        )
        _assign_dict(
            "trade_plan",
            payload.get("trade_plan"),
            params.get("trade_plan"),
        )
        _assign_dict(
            "risk_rules",
            payload.get("risk_rules"),
            params.get("risk_rules"),
        )
        _assign_dict(
            "position_sizing",
            payload.get("position_sizing"),
            params.get("position_sizing"),
        )
        _assign_dict(
            "rebalance_rule",
            payload.get("rebalance_rule"),
            params.get("rebalance_rule"),
        )
        _assign_dict(
            "portfolio_spec",
            payload.get("portfolio_spec"),
            params.get("portfolio_spec"),
        )
        _assign_dict(
            "execution_assumptions",
            payload.get("execution_assumptions"),
            params.get("execution_assumptions"),
        )
        _assign_dict(
            "validation_profile",
            payload.get("validation_profile"),
            params.get("validation_profile"),
        )
        _assign_dict(
            "targeting_policy",
            payload.get("targeting_policy"),
            params.get("targeting_policy"),
        )
        _assign_dict(
            "factor_pool_validation_summary",
            payload.get("factor_pool_validation_summary"),
            params.get("factor_pool_validation_summary"),
            dict(payload.get("factor_pool_metadata") or {}).get("validation_summary"),
        )
        _assign_dict(
            "constraint_check",
            payload.get("constraint_check"),
            params.get("constraint_check"),
        )
        # Risk must replay the same target allocation and execution costs as
        # the primary backtest, not the statistical peer panel.
        outcome = dict(payload.get("backtest_outcome") or {})
        metrics = dict(payload.get("backtest_metrics") or {})
        primary = str(
            outcome.get("primary_validation_layer")
            or outcome.get("primary_layer")
            or metrics.get("primary_validation_layer")
            or ""
        )
        target_metrics = dict((dict(outcome.get("layers") or {}).get("target") or {}).get("metrics") or {})
        targets = _normalize_target_codes(params.get("target_symbols") or [])
        weights = dict(target_metrics.get("allocation_weights") or metrics.get("allocation_weights") or {})
        allocation_source = "target_backtest_allocation_weights"
        if not weights and len(targets) == 1 and primary == "target":
            weights = {targets[0]: 1.0}
            allocation_source = "single_target_backtest"
        assumptions = dict(outcome.get("backtest_assumptions") or metrics.get("backtest_assumptions") or {})
        required = (
            "initial_capital",
            "commission_rate",
            "slippage_bps",
            "execution_price_policy",
            "market_ruleset",
            "sell_tax_rate",
            "min_trade_lot",
            "t_plus_one",
        )
        missing = [key for key in required if assumptions.get(key) is None]
        execution = dict(assumptions)
        if not missing:
            execution["commission"] = assumptions["commission_rate"]
            execution["slippage"] = float(assumptions["slippage_bps"]) / 10000.0
        params["target_risk_contract"] = {
            "version": "target_risk.v1",
            "target_codes": targets,
            "primary_layer": primary,
            "allocation_weights": weights,
            "allocation_source": allocation_source,
            "execution_kwargs": execution,
            "missing_execution_fields": missing,
            "portfolio_engine_used": bool(
                target_metrics.get("portfolio_engine_used")
                or metrics.get("portfolio_engine_used")
                or outcome.get("portfolio_backtest_mode") == "portfolio_engine_shared_cash"
                or metrics.get("portfolio_backtest_mode") == "portfolio_engine_shared_cash"
            ),
            "tested_object_hash": outcome.get("tested_object_hash") or payload.get("tested_object_hash"),
            "current_tested_object_hash": payload.get("tested_object_hash") or params.get("tested_object_hash"),
            "benchmark_code": str(params.get("benchmark_code") or "sh000300"),
        }
        return params

    @classmethod
    def _candidate_strategy_profile(
        cls,
        candidate: Optional[dict],
        existing: Optional[dict] = None,
    ) -> dict[str, Any]:
        payload = dict(candidate or {})
        existing_payload = dict(existing or {})
        if not payload and not existing_payload:
            return {}

        params = dict(payload.get("params") or {})
        existing_params = dict(existing_payload.get("params") or {})
        existing_provenance = dict(existing_params.get("candidate_provenance") or {})
        explicit_profile = cls._normalize_object_dict(
            payload.get("strategy_profile")
            or params.get("strategy_profile")
            or existing_provenance.get("strategy_profile")
            or existing_payload.get("strategy_profile")
            or existing_params.get("strategy_profile")
            or {}
        )
        merged_candidate = {
            **existing_payload,
            **payload,
            "params": {**existing_params, **params},
        }
        inferred_profile = cls._normalize_object_dict(infer_candidate_strategy_profile(merged_candidate))
        return {**inferred_profile, **explicit_profile}

    @classmethod
    def _candidate_provenance(cls, candidate: Optional[dict], existing: Optional[dict] = None) -> dict[str, Any]:
        payload = dict(candidate or {})
        existing_payload = dict(existing or {})
        params = dict(payload.get("params") or {})
        existing_params = dict(existing_payload.get("params") or {})
        params_provenance = {
            key: params.get(key)
            for key in (
                "source_candidate_artifact_id",
                "source_generation_artifact_id",
                "source_validation_artifact_id",
                "memory_record_id",
                "candidate_family",
                "candidate_name",
                "candidate_grade",
                "candidate_registry_stage",
                "validation_score",
                "expected_regime",
                "expected_holding_period",
                "latest_validation_at",
                "latest_validation_age_days",
                "admission_block_reasons",
                "candidate_evidence_status",
                "holding_period_bucket",
                "pool_profile",
                "volatility_bucket",
                "liquidity_bucket",
                "family_mix_constraints",
                "alpha_source",
                "risk_level",
                "regime_fit",
                "generator_mode",
                "generator_type",
                "direction_bias",
                "candidate_family_id",
                "validation_profile",
                "target_symbol_count",
            )
            if params.get(key) not in (None, [], {}, "")
        }
        if "validation_score" not in params_provenance and params.get("candidate_validation_score") not in (
            None,
            [],
            {},
            "",
        ):
            params_provenance["validation_score"] = params.get("candidate_validation_score")
        if "validation_profile" not in params_provenance and params.get("validation_profile_name") not in (
            None,
            [],
            {},
            "",
        ):
            params_provenance["validation_profile"] = params.get("validation_profile_name")
        explicit_provenance = dict(
            {
                **params_provenance,
                **dict(payload.get("candidate_provenance") or params.get("candidate_provenance") or {}),
            }
        )
        existing_provenance = {
            **dict(existing_params.get("candidate_provenance") or {}),
            **explicit_provenance,
        }
        strategy_profile = cls._candidate_strategy_profile(payload, existing_payload)
        research_task = _normalize_research_task_contract(
            payload.get("research_task") or existing_params.get("research_task") or {}
        )
        event_context = dict(payload.get("event_context") or {}) or dict(research_task.get("event_context") or {})

        source_candidate_artifact_id = (
            str(
                payload.get("source_candidate_artifact_id")
                or research_task.get("source_candidate_artifact_id")
                or event_context.get("source_candidate_artifact_id")
                or existing_provenance.get("source_candidate_artifact_id")
                or ""
            ).strip()
            or None
        )
        candidate_family = (
            str(
                payload.get("candidate_family")
                or research_task.get("candidate_family")
                or strategy_profile.get("strategy_family")
                or existing_provenance.get("candidate_family")
                or ""
            ).strip()
            or None
        )
        candidate_name = (
            str(
                payload.get("candidate_name")
                or research_task.get("candidate_name")
                or existing_provenance.get("candidate_name")
                or payload.get("name")
                or ""
            ).strip()
            or None
        )
        candidate_grade = (
            str(
                payload.get("candidate_grade")
                or research_task.get("candidate_grade")
                or existing_provenance.get("candidate_grade")
                or ""
            ).strip()
            or None
        )
        validation_score = cls._normalize_optional_float(
            payload.get("validation_score")
            if payload.get("validation_score") is not None
            else research_task.get("validation_score")
        )
        if validation_score is None:
            validation_score = cls._normalize_optional_float(existing_provenance.get("validation_score"))
        expected_regime = cls._normalize_string_list(
            payload.get("expected_regime")
            or research_task.get("expected_regime")
            or existing_provenance.get("expected_regime")
            or []
        )
        expected_holding_period = cls._normalize_optional_int(
            payload.get("expected_holding_period")
            if payload.get("expected_holding_period") is not None
            else research_task.get("expected_holding_period")
        )
        if expected_holding_period is None:
            expected_holding_period = cls._normalize_optional_int(
                existing_provenance.get("expected_holding_period")
            )
        source_generation_artifact_id = (
            str(
                payload.get("source_generation_artifact_id")
                or research_task.get("source_generation_artifact_id")
                or existing_provenance.get("source_generation_artifact_id")
                or ""
            ).strip()
            or None
        )
        source_validation_artifact_id = (
            str(
                payload.get("source_validation_artifact_id")
                or research_task.get("source_validation_artifact_id")
                or source_candidate_artifact_id
                or existing_provenance.get("source_validation_artifact_id")
                or ""
            ).strip()
            or None
        )
        memory_record_id = (
            str(
                payload.get("memory_record_id")
                or research_task.get("memory_record_id")
                or existing_provenance.get("memory_record_id")
                or ""
            ).strip()
            or None
        )
        candidate_registry_stage = (
            str(
                payload.get("candidate_registry_stage")
                or research_task.get("candidate_registry_stage")
                or existing_provenance.get("candidate_registry_stage")
                or ""
            ).strip()
            or None
        )
        latest_validation_at = (
            str(
                payload.get("latest_validation_at")
                or research_task.get("latest_validation_at")
                or existing_provenance.get("latest_validation_at")
                or ""
            ).strip()
            or None
        )
        latest_validation_age_days = cls._normalize_optional_int(
            payload.get("latest_validation_age_days")
            if payload.get("latest_validation_age_days") is not None
            else research_task.get("latest_validation_age_days")
        )
        if latest_validation_age_days is None:
            latest_validation_age_days = cls._normalize_optional_int(
                existing_provenance.get("latest_validation_age_days")
            )
        admission_block_reasons = cls._normalize_string_list(
            payload.get("admission_block_reasons")
            or research_task.get("admission_block_reasons")
            or existing_provenance.get("admission_block_reasons")
            or [],
            limit=12,
        )
        candidate_evidence_status = dict(
            payload.get("candidate_evidence_status")
            or research_task.get("candidate_evidence_status")
            or existing_provenance.get("candidate_evidence_status")
            or {}
        )
        holding_period_bucket = (
            str(
                payload.get("holding_period_bucket")
                or research_task.get("holding_period_bucket")
                or strategy_profile.get("holding_period_bucket")
                or existing_provenance.get("holding_period_bucket")
                or ""
            ).strip()
            or None
        )
        alpha_source = (
            str(
                payload.get("alpha_source")
                or research_task.get("alpha_source")
                or strategy_profile.get("alpha_source")
                or existing_provenance.get("alpha_source")
                or ""
            ).strip()
            or None
        )
        risk_level = (
            str(
                payload.get("risk_level")
                or research_task.get("risk_level")
                or strategy_profile.get("risk_level")
                or existing_provenance.get("risk_level")
                or ""
            ).strip()
            or None
        )
        regime_fit = (
            str(
                payload.get("regime_fit")
                or research_task.get("regime_fit")
                or strategy_profile.get("regime_fit")
                or existing_provenance.get("regime_fit")
                or ""
            ).strip()
            or None
        )
        generator_mode = (
            str(
                payload.get("generator_mode")
                or strategy_profile.get("generator_mode")
                or existing_provenance.get("generator_mode")
                or ""
            ).strip()
            or None
        )
        direction_bias = (
            str(
                payload.get("direction_bias")
                or strategy_profile.get("direction_bias")
                or existing_provenance.get("direction_bias")
                or ""
            ).strip()
            or None
        )
        candidate_family_id = (
            str(
                payload.get("candidate_family_id")
                or strategy_profile.get("candidate_family_id")
                or existing_provenance.get("candidate_family_id")
                or ""
            ).strip()
            or None
        )
        validation_profile_name = (
            str(
                payload.get("validation_profile_name")
                or strategy_profile.get("validation_profile")
                or existing_provenance.get("validation_profile")
                or ""
            ).strip()
            or None
        )
        target_symbol_count = cls._normalize_optional_int(
            payload.get("target_symbol_count")
            if payload.get("target_symbol_count") is not None
            else strategy_profile.get("target_symbol_count")
        )
        if target_symbol_count is None:
            target_symbol_count = cls._normalize_optional_int(existing_provenance.get("target_symbol_count"))
        pool_profile = (
            str(
                payload.get("pool_profile")
                or research_task.get("pool_profile")
                or strategy_profile.get("pool_profile")
                or existing_provenance.get("pool_profile")
                or ""
            ).strip()
            or None
        )
        volatility_bucket = (
            str(
                payload.get("volatility_bucket")
                or research_task.get("volatility_bucket")
                or strategy_profile.get("volatility_bucket")
                or existing_provenance.get("volatility_bucket")
                or ""
            ).strip()
            or None
        )
        liquidity_bucket = (
            str(
                payload.get("liquidity_bucket")
                or research_task.get("liquidity_bucket")
                or strategy_profile.get("liquidity_bucket")
                or existing_provenance.get("liquidity_bucket")
                or ""
            ).strip()
            or None
        )
        family_mix_constraints = cls._normalize_object_dict(
            payload.get("family_mix_constraints")
            or research_task.get("family_mix_constraints")
            or existing_provenance.get("family_mix_constraints")
            or {}
        )

        provenance = {
            "source_candidate_artifact_id": source_candidate_artifact_id,
            "source_generation_artifact_id": source_generation_artifact_id,
            "source_validation_artifact_id": source_validation_artifact_id,
            "memory_record_id": memory_record_id,
            "candidate_family": candidate_family,
            "candidate_name": candidate_name,
            "candidate_grade": candidate_grade,
            "candidate_registry_stage": candidate_registry_stage,
            "validation_score": validation_score,
            "expected_regime": expected_regime,
            "expected_holding_period": expected_holding_period,
            "latest_validation_at": latest_validation_at,
            "latest_validation_age_days": latest_validation_age_days,
            "admission_block_reasons": admission_block_reasons,
            "candidate_evidence_status": candidate_evidence_status,
            "strategy_profile": strategy_profile,
            "holding_period_bucket": holding_period_bucket,
            "pool_profile": pool_profile,
            "volatility_bucket": volatility_bucket,
            "liquidity_bucket": liquidity_bucket,
            "family_mix_constraints": family_mix_constraints,
            "alpha_source": alpha_source,
            "risk_level": risk_level,
            "regime_fit": regime_fit,
            "generator_mode": generator_mode,
            "direction_bias": direction_bias,
            "candidate_family_id": candidate_family_id,
            "validation_profile": validation_profile_name,
            "target_symbol_count": target_symbol_count,
            "task_source": str(research_task.get("task_source") or "").strip() or None,
            "task_id": str(research_task.get("task_id") or "").strip() or None,
            "task_key": str(research_task.get("task_key") or "").strip() or None,
            "event_id": str(research_task.get("event_id") or event_context.get("event_id") or "").strip() or None,
            "theme_code": str(research_task.get("theme_code") or event_context.get("theme_code") or "").strip()
            or None,
        }
        if explicit_provenance:
            provenance.update(
                {key: value for key, value in explicit_provenance.items() if value not in (None, [], {}, "")}
            )
        return {key: value for key, value in provenance.items() if value not in (None, [], {}, "")}

    @staticmethod
    async def _resolve_existing_strategy(candidate: dict, db) -> Optional[dict]:
        dedup_result = dict(candidate.get("dedup_result") or {})
        if not dedup_result.get("refresh_existing"):
            return None
        if str(dedup_result.get("refresh_mode") or "").strip().lower() == "spawn_revision_from_existing":
            return None
        strategy_id = str(dedup_result.get("matched_strategy_id") or "").strip()
        if not strategy_id or not hasattr(db, "get_strategy"):
            return None
        try:
            existing = await db.get_strategy(strategy_id)
        except Exception as exc:
            logger.warning("StrategySubmitter: load existing strategy failed for %s: %s", strategy_id, exc)
            return None
        return dict(existing or {}) if existing else None

    @classmethod
    def _build_strategy_data(
        cls,
        strategy_id: str,
        name: str,
        candidate: dict,
        metrics: dict,
        existing: Optional[dict] = None,
    ) -> dict:
        """构建策略记录数据。"""
        candidate = apply_resolved_candidate_envelope(candidate)
        existing = dict(existing or {})
        description = ""
        existing_params = dict(existing.get("params") or {})
        normalized_task = _normalize_research_task_contract(
            candidate.get("research_task") or existing_params.get("research_task") or {}
        )
        candidate_provenance = cls._candidate_provenance(candidate, existing)
        research_validation_contract = dict(
            candidate.get("research_validation_contract")
            or existing_params.get("research_validation_contract")
            or {}
        )
        research_validation_contract_submission_adapter = adapt_research_validation_contract_for_submission(
            research_validation_contract
        )
        prediction_trace_id = normalize_prediction_trace_id(
            candidate.get("prediction_trace_id"),
            candidate.get("trace_id"),
            fallback=existing_params.get("prediction_trace_id") or existing_params.get("trace_id"),
        )

        def _assign_if_present(target: dict, key: str, value) -> None:
            if value not in (None, [], {}, ""):
                target[key] = value

        stored_params = {
            **existing_params,
            **dict(candidate["params"] or {}),
            "target_symbols": list(candidate.get("target_symbols") or existing_params.get("target_symbols") or []),
            "stock_pool": dict(candidate.get("stock_pool") or existing_params.get("stock_pool") or {}),
            "research_task": normalized_task,
            "hypothesis": candidate.get("hypothesis") or existing_params.get("hypothesis"),
            "holding_horizon": dict(
                candidate.get("holding_horizon") or existing_params.get("holding_horizon") or {}
            ),
            "trade_plan": dict(candidate.get("trade_plan") or existing_params.get("trade_plan") or {}),
            "risk_rules": dict(candidate.get("risk_rules") or existing_params.get("risk_rules") or {}),
            "position_sizing": dict(
                candidate.get("position_sizing") or existing_params.get("position_sizing") or {}
            ),
            "execution_notes": candidate.get("execution_notes") or existing_params.get("execution_notes"),
            "rebalance_rule": dict(candidate.get("rebalance_rule") or existing_params.get("rebalance_rule") or {}),
            "portfolio_spec": dict(candidate.get("portfolio_spec") or existing_params.get("portfolio_spec") or {}),
            "execution_assumptions": dict(
                candidate.get("execution_assumptions") or existing_params.get("execution_assumptions") or {}
            ),
            "runtime_playbook": dict(
                candidate.get("runtime_playbook") or existing_params.get("runtime_playbook") or {}
            ),
            "validation_profile": dict(
                candidate.get("validation_profile") or existing_params.get("validation_profile") or {}
            ),
            "targeting_policy": dict(
                candidate.get("targeting_policy") or existing_params.get("targeting_policy") or {}
            ),
            "constraint_check": dict(
                candidate.get("constraint_check") or existing_params.get("constraint_check") or {}
            ),
            "task_signature": _build_task_signature(normalized_task),
        }
        if research_validation_contract_submission_adapter:
            stored_params["validation_profile"] = {
                **dict(research_validation_contract_submission_adapter.get("validation_profile") or {}),
                **dict(stored_params.get("validation_profile") or {}),
            }
        _assign_if_present(stored_params, "research_validation_contract", research_validation_contract)
        _assign_if_present(
            stored_params,
            "research_validation_contract_submission_adapter",
            research_validation_contract_submission_adapter,
        )
        _assign_if_present(
            stored_params,
            "research_protocol_version",
            candidate.get("research_protocol_version")
            or existing_params.get("research_protocol_version")
            or research_validation_contract_submission_adapter.get("research_protocol_version"),
        )
        _assign_if_present(
            stored_params,
            "candidate_contract_version",
            candidate.get("candidate_contract_version") or existing_params.get("candidate_contract_version"),
        )
        _assign_if_present(
            stored_params,
            "spec_completeness",
            candidate.get("spec_completeness") or existing_params.get("spec_completeness"),
        )
        _assign_if_present(
            stored_params,
            "field_provenance",
            dict(candidate.get("field_provenance") or existing_params.get("field_provenance") or {}),
        )
        _assign_if_present(
            stored_params,
            "field_provenance_summary",
            dict(
                candidate.get("field_provenance_summary")
                or existing_params.get("field_provenance_summary")
                or research_validation_contract_submission_adapter.get("field_provenance_summary")
                or {}
            ),
        )
        _assign_if_present(
            stored_params,
            "completion_issues",
            list(
                candidate.get("completion_issues")
                or existing_params.get("completion_issues")
                or research_validation_contract_submission_adapter.get("completion_issues")
                or []
            ),
        )
        _assign_if_present(
            stored_params,
            "hard_failures",
            list(candidate.get("hard_failures") or existing_params.get("hard_failures") or []),
        )
        _assign_if_present(stored_params, "prediction_trace_id", prediction_trace_id)
        _assign_if_present(stored_params, "trace_id", prediction_trace_id)
        _assign_if_present(
            stored_params,
            "evidence_chain",
            dict(candidate.get("evidence_chain") or existing_params.get("evidence_chain") or {}),
        )
        _assign_if_present(
            stored_params,
            "prediction_contract",
            dict(candidate.get("prediction_contract") or existing_params.get("prediction_contract") or {}),
        )
        _assign_if_present(
            stored_params,
            "confidence_contract",
            dict(candidate.get("confidence_contract") or existing_params.get("confidence_contract") or {}),
        )
        _assign_if_present(
            stored_params,
            "evidence_alignment_audit",
            dict(
                candidate.get("evidence_alignment_audit") or existing_params.get("evidence_alignment_audit") or {}
            ),
        )
        _assign_if_present(
            stored_params,
            "dsl_support_audit",
            dict(candidate.get("dsl_support_audit") or existing_params.get("dsl_support_audit") or {}),
        )
        _assign_if_present(
            stored_params,
            "claim_to_trade_plan_map",
            dict(candidate.get("claim_to_trade_plan_map") or existing_params.get("claim_to_trade_plan_map") or {}),
        )
        _assign_if_present(
            stored_params,
            "semantic_contract_backfilled",
            candidate.get("semantic_contract_backfilled")
            if candidate.get("semantic_contract_backfilled") is not None
            else existing_params.get("semantic_contract_backfilled"),
        )
        if candidate.get("legacy_semantic_contract") is not None:
            stored_params["legacy_semantic_contract"] = bool(candidate.get("legacy_semantic_contract"))
        if candidate.get("contradiction_count") is not None:
            stored_params["contradiction_count"] = int(candidate.get("contradiction_count") or 0)
        if candidate.get("proxy_dependency_score") is not None:
            stored_params["proxy_dependency_score"] = candidate.get("proxy_dependency_score")
        for field_name in (
            "semantic_runtime_match",
            "runtime_family_data_source",
            "proxy_runtime_used",
            "diagnostic_only",
            "execution_readiness_tier",
            "event_prefilter",
            "semantic_contract_missing_fields",
            "execution_semantic_gap_reasons",
            "execution_semantic_mode",
            "dsl_compiled",
            "execution_semantic_gap",
        ):
            value = candidate.get(field_name)
            if value in (None, "", [], {}):
                value = existing_params.get(field_name)
            _assign_if_present(stored_params, field_name, value)
        for runtime_struct_field in (
            "instrument_profile",
            "trade_plan_to_dsl_map",
            "execution_semantic_contract",
            "fundamental_runtime_contract",
        ):
            _assign_if_present(
                stored_params,
                runtime_struct_field,
                dict(candidate.get(runtime_struct_field) or existing_params.get(runtime_struct_field) or {}),
            )
        if candidate_provenance:
            stored_params["candidate_provenance"] = candidate_provenance
            if candidate_provenance.get("source_candidate_artifact_id"):
                stored_params["source_candidate_artifact_id"] = candidate_provenance.get(
                    "source_candidate_artifact_id"
                )
            if candidate_provenance.get("source_generation_artifact_id"):
                stored_params["source_generation_artifact_id"] = candidate_provenance.get(
                    "source_generation_artifact_id"
                )
            if candidate_provenance.get("source_validation_artifact_id"):
                stored_params["source_validation_artifact_id"] = candidate_provenance.get(
                    "source_validation_artifact_id"
                )
            if candidate_provenance.get("memory_record_id"):
                stored_params["candidate_memory_record_id"] = candidate_provenance.get("memory_record_id")
            _assign_if_present(
                stored_params,
                "strategy_profile",
                dict(candidate_provenance.get("strategy_profile") or stored_params.get("strategy_profile") or {}),
            )
            if candidate_provenance.get("candidate_family"):
                stored_params["candidate_family"] = candidate_provenance.get("candidate_family")
            _assign_if_present(
                stored_params, "candidate_family_id", candidate_provenance.get("candidate_family_id")
            )
            _assign_if_present(
                stored_params, "holding_period_bucket", candidate_provenance.get("holding_period_bucket")
            )
            _assign_if_present(stored_params, "alpha_source", candidate_provenance.get("alpha_source"))
            _assign_if_present(stored_params, "risk_level", candidate_provenance.get("risk_level"))
            _assign_if_present(stored_params, "regime_fit", candidate_provenance.get("regime_fit"))
            _assign_if_present(stored_params, "generator_mode", candidate_provenance.get("generator_mode"))
            _assign_if_present(stored_params, "direction_bias", candidate_provenance.get("direction_bias"))
            _assign_if_present(
                stored_params, "validation_profile_name", candidate_provenance.get("validation_profile")
            )
            _assign_if_present(
                stored_params, "target_symbol_count", candidate_provenance.get("target_symbol_count")
            )
            if candidate_provenance.get("candidate_registry_stage"):
                stored_params["candidate_registry_stage"] = candidate_provenance.get("candidate_registry_stage")
            if candidate_provenance.get("validation_score") is not None:
                stored_params["candidate_validation_score"] = candidate_provenance.get("validation_score")
            if candidate_provenance.get("expected_regime"):
                stored_params["expected_regime"] = list(candidate_provenance.get("expected_regime") or [])
            if candidate_provenance.get("expected_holding_period") is not None:
                stored_params["expected_holding_period"] = candidate_provenance.get("expected_holding_period")
            if candidate_provenance.get("latest_validation_at"):
                stored_params["candidate_latest_validation_at"] = candidate_provenance.get("latest_validation_at")
            if candidate_provenance.get("latest_validation_age_days") is not None:
                stored_params["candidate_latest_validation_age_days"] = candidate_provenance.get(
                    "latest_validation_age_days"
                )
            if candidate_provenance.get("admission_block_reasons"):
                stored_params["candidate_admission_block_reasons"] = list(
                    candidate_provenance.get("admission_block_reasons") or []
                )
            if candidate_provenance.get("candidate_evidence_status"):
                stored_params["candidate_evidence_status"] = dict(
                    candidate_provenance.get("candidate_evidence_status") or {}
                )
        if candidate.get("selection_logic") or existing_params.get("selection_logic"):
            stored_params["selection_logic"] = list(
                candidate.get("selection_logic") or existing_params.get("selection_logic") or []
            )
        if candidate.get("incubation_budget"):
            stored_params["incubation_budget"] = dict(candidate.get("incubation_budget") or {})
        strategy_explanation = build_strategy_explanation(
            {
                **existing,
                **dict(candidate or {}),
                "id": strategy_id,
                "strategy_id": strategy_id,
                "name": name,
                "strategy_type": candidate["strategy_type"],
                "params": dict(stored_params),
                "tags": list(
                    dict.fromkeys(
                        [
                            *(existing.get("tags") or []),
                            "auto_generated",
                            "factory",
                            candidate["strategy_type"],
                            *(candidate.get("tags") or []),
                        ]
                    )
                ),
            },
            metrics=metrics,
            existing=existing,
            source="strategy_factory_submit",
        )
        if strategy_explanation:
            stored_params["strategy_explanation"] = strategy_explanation
            description = render_strategy_description(
                name,
                strategy_explanation,
                metrics=metrics,
            )
        if not description:
            description = f"{name}\nGenerated reason: {candidate.get('spawn_reason', '')}"
        contract_source = {
            **existing,
            **dict(candidate or {}),
            "id": strategy_id,
            "strategy_id": strategy_id,
            "name": name,
            "strategy_type": candidate["strategy_type"],
            "params": dict(stored_params),
            "target_symbols": list(stored_params.get("target_symbols") or []),
            "stock_pool": dict(stored_params.get("stock_pool") or {}),
            "research_task": dict(stored_params.get("research_task") or {}),
        }
        trade_prediction_seed_params = dict(stored_params)
        explicit_trade_prediction_contract = dict(
            candidate.get("trade_prediction_contract") or stored_params.get("trade_prediction_contract") or {}
        )
        if explicit_trade_prediction_contract:
            explicit_trade_prediction_contract["strategy_id"] = strategy_id
            contract_source["trade_prediction_contract"] = explicit_trade_prediction_contract
            trade_prediction_seed_params["trade_prediction_contract"] = explicit_trade_prediction_contract
        from ...contracts.trade_prediction_contract import (
            freeze_trade_prediction_contract,
        )

        frozen_trade_prediction = freeze_trade_prediction_contract(
            {
                **contract_source,
                "id": strategy_id,
                "strategy_id": strategy_id,
                "trade_prediction_contract": explicit_trade_prediction_contract,
                "params": trade_prediction_seed_params,
            }
        )
        stored_params["trade_prediction_contract"] = dict(frozen_trade_prediction.get("contract") or {})
        stored_params["trade_prediction_contract_status"] = frozen_trade_prediction.get("status")
        stored_params["trade_prediction_contract_hash"] = frozen_trade_prediction.get("contract_hash")
        stored_params["trade_prediction_contract_missing_fields"] = list(
            frozen_trade_prediction.get("missing_fields") or []
        )
        stored_params["trade_prediction_contract_reject_reasons"] = list(
            frozen_trade_prediction.get("reject_reasons") or []
        )
        contract_source["params"] = dict(stored_params)
        contract_snapshot = build_portfolio_candidate_contract(contract_source)
        resolved_candidate_envelope = build_resolved_candidate_envelope(contract_source)
        stored_params["candidate_contract_snapshot"] = contract_snapshot
        stored_params["candidate_contract_hash"] = build_candidate_contract_hash(contract=contract_snapshot)
        stored_params["execution_contract_hash"] = str(
            resolved_candidate_envelope.get("execution_contract_hash") or ""
        ).strip() or build_execution_contract_hash(contract=contract_snapshot)
        stored_params["tested_object_hash"] = str(
            resolved_candidate_envelope.get("tested_object_hash") or ""
        ).strip() or build_tested_object_hash(contract_source)
        # Keep the small input references independently of optional research blobs.
        if normalized_task.get("source_doc_uids"):
            stored_params["event_input_refs"] = {
                key: normalized_task.get(key) for key in
                ("event_id", "event_anchor_id", "source_doc_uids", "evidence_time", "target_symbols")
            }
        stored_params["candidate_identity_signature"] = build_candidate_identity_signature(contract_source)
        stored_params["candidate_lineage_contract"] = dict(contract_snapshot.get("lineage") or {})
        stored_params["logic_signature"] = str(resolved_candidate_envelope.get("logic_signature") or "")
        stored_params["dsl_signature"] = str(resolved_candidate_envelope.get("dsl_signature") or "")
        stored_params["factor_signature"] = str(resolved_candidate_envelope.get("factor_signature") or "")
        stored_params["entry_exit_signature"] = str(resolved_candidate_envelope.get("entry_exit_signature") or "")
        stored_params["resolved_candidate_envelope"] = resolved_candidate_envelope
        return {
            "id": strategy_id,
            "name": name,
            "description": description,
            "author_id": existing.get("author_id") or "strategy_factory",
            "strategy_type": candidate["strategy_type"],
            "params": stored_params,
            "factor_weights": dict(
                (candidate["params"] or {}).get("factor_weights", existing.get("factor_weights") or {})
            ),
            "status": existing.get("status") or "draft",
            "prediction_trace_id": prediction_trace_id or None,
            "trace_id": prediction_trace_id or None,
            "research_protocol_version": stored_params.get("research_protocol_version"),
            "candidate_contract_version": stored_params.get("candidate_contract_version"),
            "spec_completeness": stored_params.get("spec_completeness"),
            "field_provenance_summary": dict(stored_params.get("field_provenance_summary") or {}),
            "completion_issues": list(stored_params.get("completion_issues") or []),
            "hard_failures": list(stored_params.get("hard_failures") or []),
            "tags": list(
                dict.fromkeys(
                    [
                        *(existing.get("tags") or []),
                        "auto_generated",
                        "factory",
                        candidate["strategy_type"],
                        *(candidate.get("tags") or []),
                        *(strategy_explanation.get("labels") or []),
                    ]
                )
            ),
        }

    @classmethod
    def bind(cls, strategy_id, name, candidate, metrics, existing_strategy):
        backtest_metrics_contract = dict(
            candidate.get("backtest_metrics_contract") or metrics.get("backtest_metrics_contract") or {}
        )
        data = cls._build_strategy_data(strategy_id, name, candidate, metrics, existing=existing_strategy)
        candidate = apply_resolved_candidate_envelope(
            {
                **dict(candidate or {}),
                "id": strategy_id,
                "name": name,
                "params": dict(data.get("params") or {}),
                "target_symbols": list(
                    (data.get("params") or {}).get("target_symbols") or candidate.get("target_symbols") or []
                ),
                "stock_pool": dict(
                    (data.get("params") or {}).get("stock_pool") or candidate.get("stock_pool") or {}
                ),
                "research_task": dict(
                    (data.get("params") or {}).get("research_task") or candidate.get("research_task") or {}
                ),
                "validation_profile": dict(
                    (data.get("params") or {}).get("validation_profile")
                    or candidate.get("validation_profile")
                    or {}
                ),
                "targeting_policy": dict(
                    (data.get("params") or {}).get("targeting_policy") or candidate.get("targeting_policy") or {}
                ),
                "constraint_check": dict(
                    (data.get("params") or {}).get("constraint_check") or candidate.get("constraint_check") or {}
                ),
                "candidate_contract_snapshot": dict(
                    (data.get("params") or {}).get("candidate_contract_snapshot") or {}
                ),
                "candidate_contract_hash": str((data.get("params") or {}).get("candidate_contract_hash") or ""),
                "execution_contract_hash": str((data.get("params") or {}).get("execution_contract_hash") or ""),
                "tested_object_hash": str((data.get("params") or {}).get("tested_object_hash") or ""),
                "candidate_identity_signature": str(
                    (data.get("params") or {}).get("candidate_identity_signature") or ""
                ),
                "candidate_lineage_contract": dict(
                    (data.get("params") or {}).get("candidate_lineage_contract") or {}
                ),
                "logic_signature": str((data.get("params") or {}).get("logic_signature") or ""),
                "dsl_signature": str((data.get("params") or {}).get("dsl_signature") or ""),
                "factor_signature": str((data.get("params") or {}).get("factor_signature") or ""),
                "entry_exit_signature": str((data.get("params") or {}).get("entry_exit_signature") or ""),
                "prediction_trace_id": str(
                    (data.get("params") or {}).get("prediction_trace_id")
                    or candidate.get("prediction_trace_id")
                    or ""
                ),
                "trace_id": str((data.get("params") or {}).get("trace_id") or candidate.get("trace_id") or ""),
                "research_validation_contract": dict(
                    (data.get("params") or {}).get("research_validation_contract")
                    or candidate.get("research_validation_contract")
                    or {}
                ),
                "research_validation_contract_submission_adapter": dict(
                    (data.get("params") or {}).get("research_validation_contract_submission_adapter")
                    or candidate.get("research_validation_contract_submission_adapter")
                    or {}
                ),
                "research_protocol_version": str(
                    (data.get("params") or {}).get("research_protocol_version")
                    or candidate.get("research_protocol_version")
                    or ""
                ),
                "candidate_contract_version": str(
                    (data.get("params") or {}).get("candidate_contract_version")
                    or candidate.get("candidate_contract_version")
                    or ""
                ),
                "spec_completeness": str(
                    (data.get("params") or {}).get("spec_completeness") or candidate.get("spec_completeness") or ""
                ),
                "field_provenance": dict(
                    (data.get("params") or {}).get("field_provenance") or candidate.get("field_provenance") or {}
                ),
                "field_provenance_summary": dict(
                    (data.get("params") or {}).get("field_provenance_summary")
                    or candidate.get("field_provenance_summary")
                    or {}
                ),
                "completion_issues": list(
                    (data.get("params") or {}).get("completion_issues") or candidate.get("completion_issues") or []
                ),
                "hard_failures": list(
                    (data.get("params") or {}).get("hard_failures") or candidate.get("hard_failures") or []
                ),
                "backtest_metrics": dict(metrics or {}),
                "backtest_metrics_contract": dict(backtest_metrics_contract or {}),
            }
        )
        return candidate, data

    @classmethod
    async def prepare(cls, candidate, snapshot, db, *, options: SubmissionExecutionOptions) -> SubmissionContext:
        candidate = apply_resolved_candidate_envelope(candidate)
        candidate = AdmissionPlan._ensure_runtime_playbook(candidate)
        existing_strategy = await cls._resolve_existing_strategy(candidate, db)
        strategy_id = str((existing_strategy or {}).get("id") or f"factory_{int(_time.time())}_{uuid4().hex[:8]}")
        name = cls._candidate_name(candidate, existing_strategy)
        metrics = dict(candidate.get("backtest_metrics") or {})
        backtest_metrics_contract = dict(
            candidate.get("backtest_metrics_contract") or metrics.get("backtest_metrics_contract") or {}
        )
        if backtest_metrics_contract and not metrics.get("backtest_metrics_contract"):
            metrics["backtest_metrics_contract"] = backtest_metrics_contract
        semantic_audit: dict[str, Any] = {}
        if _semantic_contract_feature_enabled():
            candidate = ensure_candidate_semantic_contract(candidate)
            candidate["confidence_contract"] = synthesize_confidence_contract(candidate)
            semantic_audit = audit_candidate_semantic_contract(candidate)
            candidate = _apply_candidate_semantic_contract(candidate, semantic_audit)
        gate_a_override = _build_gate_a_spec_override(candidate)
        candidate, data = cls.bind(strategy_id, name, candidate, metrics, existing_strategy)
        if _semantic_contract_feature_enabled():
            candidate = _apply_candidate_semantic_contract(candidate, semantic_audit)
        return SubmissionContext(
            strategy_id=strategy_id,
            name=name,
            candidate=candidate,
            snapshot=snapshot,
            data=data,
            metrics=metrics,
            existing=existing_strategy,
            semantic_audit=semantic_audit,
            gate_a_override=gate_a_override,
            options=options,
        )

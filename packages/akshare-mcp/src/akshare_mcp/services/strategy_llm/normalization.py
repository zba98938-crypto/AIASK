"""Validate strategy contracts and normalize candidate payloads and DSL."""
from __future__ import annotations

from typing import Any, Optional

from strategy_factory.api.semantic_contract import (
    apply_target_symbol_policy,
    build_target_alignment_contract,
    ensure_candidate_semantic_contract,
    normalize_research_task_contract,
    resolve_candidate_validation_profile,
    synthesize_confidence_contract,
    validate_precompile_candidate_contract,
)

from ..strategy_open_dsl import compile_open_dsl_candidate, is_open_dsl_candidate
from ..strategy_spec import (
    _default_holding_horizon,
    _default_position_sizing,
    _default_rebalance_rule,
    _default_risk_rules,
    _default_targeting_policy,
    _default_trade_plan,
)


class CandidateNormalization:
    _LEGACY_PORTFOLIO_REQUIRED_KEYS = ("position_assumption", "target_weight_scheme")
    _LEGACY_EXECUTION_REQUIRED_KEYS = ("commission_rate", "slippage_bps", "tradability_filter", "slippage_model")
    _LEGACY_VALIDATION_REQUIRED_KEYS = ("profile", "validation_focus", "primary_validation_layer")

    @staticmethod
    def _normalize_analysis(analysis: Any) -> dict[str, Any]:
        if not isinstance(analysis, dict):
            return {}
        normalized: dict[str, Any] = {}
        for key in ("market_regime", "style_bias", "hypothesis", "selection_notes", "risk_focus", "evidence", "universe_view", "selection_plan", "trade_plan"):
            value = analysis.get(key)
            if value is None:
                continue
            if isinstance(value, list):
                normalized[key] = [str(item) for item in value[:6]]
            elif isinstance(value, dict):
                normalized[key] = value
            else:
                normalized[key] = str(value)
        for key, value in analysis.items():
            if key not in normalized and len(normalized) < 10:
                normalized[key] = value
        return normalized

    @staticmethod
    def _normalize_code_list(values: Any, limit: int = 12) -> list[str]:
        codes: list[str] = []
        seen: set[str] = set()

        def visit(value: Any):
            if value is None:
                return
            if isinstance(value, dict):
                for key in ('code', 'symbol', 'stock_code'):
                    if value.get(key) is not None:
                        visit(value.get(key))
                for key in ('codes', 'symbols', 'stock_codes', 'target_symbols'):
                    if value.get(key) is not None:
                        visit(value.get(key))
                return
            if isinstance(value, (list, tuple, set)):
                for item in value:
                    visit(item)
                return
            raw = str(value or '').strip()
            if not raw:
                return
            if any(sep in raw for sep in [',', ';', '|', '\n', '\t', ' ']):
                normalized = raw.replace(';', ',').replace('|', ',').replace('\n', ',').replace('\t', ',').replace(' ', ',')
                for part in normalized.split(','):
                    visit(part)
                return
            code = raw.split('.')[0].strip()
            if not code or code in seen:
                return
            seen.add(code)
            codes.append(code)

        visit(values)
        return codes[: max(1, min(int(limit or 12), 40))]

    @staticmethod
    def _contract_value_missing(value: Any) -> bool:
        return value in (None, "", [], {})

    @classmethod
    def _has_required_contract_keys(
        cls,
        payload: Any,
        *,
        required_keys: tuple[str, ...],
    ) -> bool:
        if not isinstance(payload, dict) or not payload:
            return False
        return all(not cls._contract_value_missing(payload.get(key)) for key in required_keys)

    @classmethod
    def _canonicalize_validation_profile(
        cls,
        candidate: dict[str, Any],
        *,
        strategy_type: str,
        normalized_task: dict[str, Any],
        validation_profile: Any,
    ) -> dict[str, Any]:
        explicit_profile = dict(validation_profile or {}) if isinstance(validation_profile, dict) else {}
        canonical_profile = resolve_candidate_validation_profile(
            {
                "strategy_type": strategy_type,
                "research_task": dict(normalized_task),
            },
            research_task=normalized_task,
        )
        if not cls._has_required_contract_keys(
            explicit_profile,
            required_keys=cls._LEGACY_VALIDATION_REQUIRED_KEYS,
        ):
            return dict(canonical_profile)
        actual_profile = str(explicit_profile.get("profile") or "").strip().lower()
        actual_focus = str(explicit_profile.get("validation_focus") or "").strip().lower()
        actual_layer = str(explicit_profile.get("primary_validation_layer") or "").strip().lower()
        expected_profile = str(canonical_profile.get("profile") or "").strip().lower()
        expected_focus = str(canonical_profile.get("validation_focus") or "").strip().lower()
        expected_layer = str(canonical_profile.get("primary_validation_layer") or "").strip().lower()
        if (
            actual_profile == expected_profile
            and actual_focus == expected_focus
            and actual_layer == expected_layer
        ):
            return explicit_profile
        return {
            **explicit_profile,
            **canonical_profile,
        }

    @classmethod
    def _merge_precision_preferences(
        cls,
        validation_profile: dict[str, Any],
        *,
        candidate: dict[str, Any],
        normalized_task: dict[str, Any],
    ) -> dict[str, Any]:
        merged = dict(validation_profile or {})
        hypothesis_artifact = dict(candidate.get("hypothesis_artifact") or candidate.get("hypothesis_structured") or {})
        explicit_profile = dict(candidate.get("validation_profile") or {})
        for field_name in (
            "objective_profile",
            "trade_density_preference",
            "entry_selectivity",
            "regime_required",
            "cost_robust_required",
        ):
            for value in (
                explicit_profile.get(field_name),
                hypothesis_artifact.get(field_name),
                normalized_task.get(field_name),
            ):
                if value not in (None, "", [], {}):
                    merged[field_name] = value
                    break
        return merged

    @staticmethod
    def _normalize_targeting_policy_payload(
        payload: Any,
        *,
        fallback: dict[str, Any],
    ) -> dict[str, Any]:
        if isinstance(payload, dict) and payload:
            return dict(payload)
        if payload not in (None, "", [], {}):
            return {"mode": str(payload).strip()}
        return dict(fallback)

    @classmethod
    def _normalize_open_dsl_candidate_contract(
        cls,
        candidate: dict[str, Any],
        *,
        normalized_task: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        if not is_open_dsl_candidate(candidate):
            return None
        compilation = compile_open_dsl_candidate(candidate)
        if compilation.attempted and not compilation.accepted:
            candidate["_open_dsl_reject_reasons"] = list(compilation.reject_reasons)
            candidate["_open_dsl_audit"] = dict(compilation.audit or {})
            return None
        compiled = dict(compilation.compiled or {})
        params = dict(compiled.get("params") or {})
        compiled_dsl = dict(params.get("dsl") or {})
        if not compiled_dsl:
            candidate["_open_dsl_reject_reasons"] = ["open_dsl_missing:compiled_dsl"]
            candidate["_open_dsl_audit"] = dict(compilation.audit or {})
            return None
        compiled_meta = dict(compiled.get("metadata") or {})
        target_symbols = cls._normalize_code_list(
            [
                candidate.get("target_symbols"),
                candidate.get("stock_pool"),
                compiled_meta.get("target_symbols"),
                (compiled_dsl.get("metadata") or {}).get("target_symbols"),
            ],
            limit=8,
        )
        stock_pool_payload = candidate.get("stock_pool")
        stock_pool = {
            "selection_mode": "explicit" if target_symbols else "screened",
            "symbols": list(target_symbols),
        }
        if isinstance(stock_pool_payload, dict):
            stock_pool = {
                "selection_mode": str(
                    stock_pool_payload.get("selection_mode")
                    or stock_pool_payload.get("mode")
                    or stock_pool.get("selection_mode")
                    or ""
                ).strip()
                or stock_pool.get("selection_mode")
                or "screened",
                "symbols": cls._normalize_code_list(
                    stock_pool_payload.get("symbols")
                    or stock_pool_payload.get("codes")
                    or target_symbols,
                    limit=8,
                ),
                "filters": dict(stock_pool_payload.get("filters") or {}),
                "rationale": stock_pool_payload.get("rationale"),
            }
        strategy_type = str(candidate.get("strategy_type") or compiled.get("strategy_type") or "dsl_rule").strip() or "dsl_rule"
        holding_horizon = dict(candidate.get("holding_horizon") or compiled_meta.get("holding_horizon") or {})
        if not holding_horizon:
            holding_horizon = _default_holding_horizon(strategy_type, normalized_task, str(normalized_task.get("task_source") or ""))
        trade_plan = candidate.get("trade_plan")
        normalized_trade_plan = dict(trade_plan) if isinstance(trade_plan, dict) and trade_plan else _default_trade_plan(strategy_type, str(normalized_task.get("task_source") or ""))
        risk_rules = dict(candidate.get("risk_rules") or compiled_meta.get("risk_rules") or compiled_dsl.get("risk_rules") or {})
        if not risk_rules:
            risk_rules = _default_risk_rules(str(normalized_task.get("task_source") or ""), holding_horizon)
        position_sizing = candidate.get("position_sizing")
        normalized_position_sizing = dict(position_sizing) if isinstance(position_sizing, dict) and position_sizing else _default_position_sizing(target_symbols)
        rebalance_rule = candidate.get("rebalance_rule")
        normalized_rebalance_rule = dict(rebalance_rule) if isinstance(rebalance_rule, dict) and rebalance_rule else _default_rebalance_rule(strategy_type, str(normalized_task.get("task_source") or ""))
        portfolio_spec = dict(candidate.get("portfolio_spec") or {})
        if not cls._has_required_contract_keys(portfolio_spec, required_keys=cls._LEGACY_PORTFOLIO_REQUIRED_KEYS):
            portfolio_spec = {
                "position_assumption": "single_name_full_notional" if len(target_symbols) <= 1 else "equal_weight_proxy",
                "target_weight_scheme": "single_name" if len(target_symbols) <= 1 else "equal_weight",
            }
        execution_assumptions = dict(candidate.get("execution_assumptions") or {})
        if not cls._has_required_contract_keys(execution_assumptions, required_keys=cls._LEGACY_EXECUTION_REQUIRED_KEYS):
            execution_assumptions = {
                "commission_rate": 0.00025,
                "slippage_bps": 5,
                "tradability_filter": True,
                "slippage_model": "fixed",
            }
        validation_profile = cls._canonicalize_validation_profile(
            candidate,
            strategy_type=strategy_type,
            normalized_task=normalized_task,
            validation_profile=candidate.get("validation_profile"),
        )
        validation_profile = cls._merge_precision_preferences(
            validation_profile,
            candidate=candidate,
            normalized_task=normalized_task,
        )
        dsl_metadata = dict(compiled_dsl.get("metadata") or {})
        dsl_metadata.update(
            {
                "target_symbols": list(target_symbols),
                "stock_pool": dict(stock_pool),
                "portfolio_spec": dict(portfolio_spec),
                "execution_assumptions": dict(execution_assumptions),
                "validation_profile": dict(validation_profile),
                "open_dsl_audit": dict(compilation.audit or {}),
                "open_dsl_source_mode": "provider_normalize_bridge",
            }
        )
        compiled_dsl["metadata"] = dsl_metadata
        return ensure_candidate_semantic_contract({
            **dict(candidate or {}),
            "strategy_type": strategy_type,
            "dsl": compiled_dsl,
            "target_symbols": list(target_symbols),
            "stock_pool": dict(stock_pool),
            "holding_horizon": dict(holding_horizon),
            "trade_plan": dict(normalized_trade_plan),
            "risk_rules": dict(risk_rules),
            "position_sizing": dict(normalized_position_sizing),
            "execution_notes": candidate.get("execution_notes") or compiled_meta.get("execution_notes") or "prefer liquid session execution with tradability filter",
            "rebalance_rule": dict(normalized_rebalance_rule),
            "portfolio_spec": dict(portfolio_spec),
            "execution_assumptions": dict(execution_assumptions),
            "validation_profile": dict(validation_profile),
            "_open_dsl_audit": dict(compilation.audit or {}),
            "_open_dsl_compiled": True,
        })

    @classmethod
    def _require_explicit_contract_dict(
        cls,
        candidate: dict[str, Any],
        field: str,
        *,
        required_keys: tuple[str, ...],
    ) -> tuple[dict[str, Any], list[str]]:
        payload = candidate.get(field)
        if not isinstance(payload, dict) or not payload:
            return {}, [f"{field}_missing"]
        normalized = dict(payload)
        missing_keys = [
            key
            for key in required_keys
            if cls._contract_value_missing(normalized.get(key))
        ]
        if missing_keys:
            return normalized, [f"{field}_missing_keys:{','.join(missing_keys)}"]
        return normalized, []
    @classmethod
    def _normalize_candidate_payload(
        cls,
        candidate: Any,
        research_task: Optional[dict[str, Any]] = None,
        *,
        allow_legacy_contract_defaults: bool = False,
    ) -> Optional[dict[str, Any]]:
        if not isinstance(candidate, dict):
            return None
        normalized_task = normalize_research_task_contract(research_task)
        open_dsl_normalized = cls._normalize_open_dsl_candidate_contract(
            candidate,
            normalized_task=normalized_task,
        )
        if open_dsl_normalized is not None:
            candidate = open_dsl_normalized
        task_source = str(normalized_task.get('task_source') or '').strip().lower()
        research_symbols = cls._normalize_code_list(normalized_task.get('target_symbols'), limit=8)
        target_alignment_contract = dict(
            build_target_alignment_contract(normalized_task, candidate=candidate) or {}
        )
        dsl_payload = candidate.get('dsl')
        if not isinstance(dsl_payload, dict):
            dsl_payload = {
                'version': candidate.get('version'),
                'timeframe': candidate.get('timeframe'),
                'entry': candidate.get('entry'),
                'exit': candidate.get('exit'),
                'metadata': candidate.get('metadata') or {},
                'risk_rules': candidate.get('risk_rules') or {},
            }
        if not isinstance(dsl_payload, dict) or not dsl_payload.get('entry'):
            return None
        dsl = dict(dsl_payload)
        metadata = dict(dsl.get('metadata') or {})
        raw_target_symbols = cls._normalize_code_list([
            candidate.get('target_symbols'),
            candidate.get('stock_pool'),
            metadata.get('target_symbols'),
            metadata.get('stock_pool'),
        ], limit=8)
        stock_pool_payload = candidate.get('stock_pool')
        fallback_symbols = cls._normalize_code_list([
            stock_pool_payload,
            metadata.get('stock_pool'),
            research_symbols,
        ], limit=8)
        policy_result = apply_target_symbol_policy(
            raw_target_symbols,
            normalized_task,
            fallback_symbols=fallback_symbols,
            limit=8,
        )
        target_symbols = list(policy_result.get('target_symbols') or [])
        max_candidate_target_symbols = int(target_alignment_contract.get('max_candidate_target_symbols') or 0)
        if max_candidate_target_symbols > 0 and len(target_symbols) > max_candidate_target_symbols:
            target_symbols = list(target_symbols[:max_candidate_target_symbols])
        stock_pool_payload = candidate.get('stock_pool')
        stock_pool_symbols = cls._normalize_code_list([
            stock_pool_payload,
            metadata.get('stock_pool'),
            target_symbols,
        ], limit=8)
        stock_pool: dict[str, Any] = {
            'selection_mode': 'explicit' if stock_pool_symbols else 'screened',
            'symbols': stock_pool_symbols,
        }
        if isinstance(stock_pool_payload, dict):
            selection_mode = str(stock_pool_payload.get('selection_mode') or stock_pool_payload.get('mode') or stock_pool.get('selection_mode') or '').strip()
            if selection_mode:
                stock_pool['selection_mode'] = selection_mode
            filters = dict(stock_pool_payload.get('filters') or {})
            if filters:
                stock_pool['filters'] = filters
            rationale = stock_pool_payload.get('rationale')
            if rationale not in (None, ''):
                stock_pool['rationale'] = str(rationale)
        constraint_check = dict(policy_result.get('constraint_check') or {})
        if (
            constraint_check.get('expansion_applied')
            and stock_pool_symbols
            and not str(stock_pool.get('rationale') or '').strip()
        ):
            stock_pool['rationale'] = str(
                constraint_check.get('expansion_reason')
                or constraint_check.get('constraint_violation')
                or 'expanded_from_candidate_universe'
            )
        overlap_count = len(set(target_symbols).intersection(research_symbols))
        coverage_ratio = round(overlap_count / max(1, len(target_symbols)), 4) if target_symbols else 0.0
        intersection_ratio = (
            round(overlap_count / max(1, len(research_symbols)), 4)
            if research_symbols
            else None
        )
        min_coverage_ratio = float(target_alignment_contract.get('min_coverage_ratio') or 0.0)
        min_intersection_ratio = float(target_alignment_contract.get('min_intersection_ratio') or 0.0)
        min_required_overlap_count = int(target_alignment_contract.get('min_required_overlap_count') or 0)
        alignment_reject_reasons: list[str] = []
        if target_alignment_contract.get('quality_gate_enabled'):
            if not target_symbols and research_symbols:
                alignment_reject_reasons.append('empty_target_symbols_after_alignment')
            if coverage_ratio < min_coverage_ratio:
                alignment_reject_reasons.append('coverage_ratio_below_contract')
            if intersection_ratio is not None and intersection_ratio < min_intersection_ratio:
                alignment_reject_reasons.append('intersection_ratio_below_contract')
            if min_required_overlap_count > 0 and overlap_count < min_required_overlap_count:
                alignment_reject_reasons.append('target_overlap_count_below_contract')
        constraint_check['target_symbols_after_normalize'] = list(target_symbols)
        constraint_check['coverage_ratio'] = coverage_ratio
        constraint_check['intersection_ratio'] = intersection_ratio
        constraint_check['target_overlap_count'] = int(overlap_count)
        strategy_type = str(candidate.get('strategy_type') or 'dsl_rule').strip() or 'dsl_rule'
        holding_horizon = dict(candidate.get('holding_horizon') or {})
        if not holding_horizon:
            holding_horizon = dict(normalized_task.get('holding_window') or {})
        if not holding_horizon:
            holding_horizon = _default_holding_horizon(strategy_type, normalized_task, task_source)
        risk_rules = dict(candidate.get('risk_rules') or dsl.get('risk_rules') or {})
        if not risk_rules:
            risk_rules = _default_risk_rules(task_source, holding_horizon)
        rebalance_rule = dict(candidate.get('rebalance_rule') or {})
        if not rebalance_rule:
            rebalance_rule = _default_rebalance_rule(strategy_type, task_source)
        trade_plan = candidate.get('trade_plan')
        if isinstance(trade_plan, dict):
            normalized_trade_plan = dict(trade_plan)
        elif trade_plan not in (None, '', [], {}):
            normalized_trade_plan = {'summary': str(trade_plan)}
        else:
            normalized_trade_plan = _default_trade_plan(strategy_type, task_source)
        position_sizing = candidate.get('position_sizing')
        if isinstance(position_sizing, dict):
            normalized_position_sizing = dict(position_sizing)
        elif position_sizing not in (None, '', [], {}):
            normalized_position_sizing = {'summary': str(position_sizing)}
        else:
            normalized_position_sizing = _default_position_sizing(target_symbols)
        if allow_legacy_contract_defaults:
            portfolio_spec = dict(candidate.get('portfolio_spec') or {})
            if not cls._has_required_contract_keys(portfolio_spec, required_keys=cls._LEGACY_PORTFOLIO_REQUIRED_KEYS):
                portfolio_spec = {
                    'position_assumption': 'single_name_full_notional' if len(target_symbols) <= 1 else 'equal_weight_proxy',
                    'target_weight_scheme': 'single_name' if len(target_symbols) <= 1 else 'equal_weight',
                }
            execution_assumptions = dict(candidate.get('execution_assumptions') or {})
            if not cls._has_required_contract_keys(execution_assumptions, required_keys=cls._LEGACY_EXECUTION_REQUIRED_KEYS):
                execution_assumptions = {
                    'commission_rate': 0.00025,
                    'slippage_bps': 5,
                    'tradability_filter': True,
                    'slippage_model': 'fixed',
                }
            validation_profile = cls._canonicalize_validation_profile(
                candidate,
                strategy_type=strategy_type,
                normalized_task=normalized_task,
                validation_profile=candidate.get('validation_profile'),
            )
            validation_profile = cls._merge_precision_preferences(
                validation_profile,
                candidate=candidate,
                normalized_task=normalized_task,
            )
        else:
            portfolio_spec, portfolio_reject_reasons = cls._require_explicit_contract_dict(
                candidate,
                'portfolio_spec',
                required_keys=('position_assumption', 'target_weight_scheme'),
            )
            execution_assumptions, execution_reject_reasons = cls._require_explicit_contract_dict(
                candidate,
                'execution_assumptions',
                required_keys=('commission_rate', 'slippage_bps', 'tradability_filter', 'slippage_model'),
            )
            validation_profile, validation_reject_reasons = cls._require_explicit_contract_dict(
                candidate,
                'validation_profile',
                required_keys=('profile', 'validation_focus', 'primary_validation_layer'),
            )
            explicit_contract_reject_reasons = [
                *portfolio_reject_reasons,
                *execution_reject_reasons,
                *validation_reject_reasons,
            ]
            if explicit_contract_reject_reasons:
                candidate["_normalize_reject_reasons"] = list(dict.fromkeys(explicit_contract_reject_reasons))
                return None
        validation = validate_precompile_candidate_contract(
            {
                **candidate,
                'research_task': dict(normalized_task),
                'strategy_type': strategy_type,
                'target_symbols': list(target_symbols),
                'stock_pool': dict(stock_pool),
                'constraint_check': dict(constraint_check),
                'holding_horizon': dict(holding_horizon),
                'trade_plan': dict(normalized_trade_plan),
                'risk_rules': dict(risk_rules),
                'position_sizing': dict(normalized_position_sizing),
                'rebalance_rule': dict(rebalance_rule),
                'portfolio_spec': dict(portfolio_spec),
                'execution_assumptions': dict(execution_assumptions),
                'validation_profile': dict(validation_profile),
            },
            research_task=normalized_task,
            source='external_llm',
        )
        constraint_check = dict(validation.constraint_check)
        if not validation.accepted:
            candidate["_normalize_reject_reasons"] = list(validation.reject_reasons)
            candidate["_normalize_precompile_validation"] = validation.to_dict()
            return None
        portfolio_spec = dict(validation.portfolio_spec or portfolio_spec)
        execution_assumptions = dict(validation.execution_assumptions or execution_assumptions)
        validation_profile = dict(validation.validation_profile or validation_profile)
        metadata['target_symbols'] = list(target_symbols)
        metadata['stock_pool'] = stock_pool
        metadata['constraint_check'] = constraint_check
        targeting_policy = cls._normalize_targeting_policy_payload(
            metadata.get('targeting_policy'),
            fallback=_default_targeting_policy(normalized_task),
        )
        metadata['targeting_policy'] = targeting_policy
        metadata['target_alignment_contract'] = dict(target_alignment_contract)
        dsl['metadata'] = metadata
        dsl = cls._sanitize_dsl_for_candidate(dsl)
        tags = candidate.get('tags') or []
        if not isinstance(tags, list):
            tags = [tags]
        hypothesis = str(
            candidate.get('hypothesis')
            or candidate.get('rationale')
            or candidate.get('description')
            or ''
        ).strip()
        dsl['risk_rules'] = dict(risk_rules)
        execution_notes = candidate.get('execution_notes')
        if execution_notes in (None, '', [], {}):
            normalized_execution_notes = 'prefer liquid session execution with tradability filter'
        elif isinstance(execution_notes, list):
            normalized_execution_notes = [str(item) for item in execution_notes[:3] if str(item or '').strip()]
        else:
            normalized_execution_notes = str(execution_notes)
        metadata['portfolio_spec'] = dict(portfolio_spec)
        metadata['execution_assumptions'] = dict(execution_assumptions)
        metadata['validation_profile'] = dict(validation_profile)
        metadata['targeting_policy'] = dict(targeting_policy)
        metadata['constraint_check'] = dict(constraint_check)
        dsl['metadata'] = metadata
        normalized_params = {
            'dsl': dict(dsl),
            'target_symbols': list(target_symbols),
            'stock_pool': dict(stock_pool),
            'research_task': dict(normalized_task),
            'holding_horizon': dict(holding_horizon),
            'trade_plan': dict(normalized_trade_plan),
            'risk_rules': dict(risk_rules),
            'position_sizing': dict(normalized_position_sizing),
            'execution_notes': normalized_execution_notes,
            'rebalance_rule': dict(rebalance_rule),
            'portfolio_spec': dict(portfolio_spec),
            'execution_assumptions': dict(execution_assumptions),
            'validation_profile': dict(validation_profile),
            'targeting_policy': dict(targeting_policy),
            'constraint_check': dict(constraint_check),
        }
        for key in (
            'evidence_chain',
            'prediction_contract',
            'evidence_alignment_audit',
        ):
            value = candidate.get(key)
            if isinstance(value, dict) and value:
                normalized_params[key] = dict(value)
        for key in ('legacy_semantic_contract', 'contradiction_count', 'proxy_dependency_score'):
            value = candidate.get(key)
            if value not in (None, '', [], {}):
                normalized_params[key] = value
        normalized: dict[str, Any] = {
            'name': str(candidate.get('name') or '外部 AI 候选策略'),
            'strategy_type': strategy_type,
            'params': normalized_params,
            'target_symbols': list(target_symbols),
            'stock_pool': stock_pool,
            'dsl': dsl,
            'hypothesis': hypothesis,
            'holding_horizon': holding_horizon,
            'trade_plan': normalized_trade_plan,
            'risk_rules': dict(risk_rules),
            'position_sizing': normalized_position_sizing,
            'execution_notes': normalized_execution_notes,
            'rebalance_rule': rebalance_rule,
            'portfolio_spec': portfolio_spec,
            'execution_assumptions': execution_assumptions,
            'validation_profile': validation_profile,
            'targeting_policy': dict(targeting_policy),
            'target_alignment_contract': dict(target_alignment_contract),
            'constraint_check': constraint_check,
            'tags': [str(item) for item in [*tags, 'target_contract_enforced'] if str(item or '').strip()][:8],
        }
        for key in (
            'evidence_chain',
            'prediction_contract',
            'evidence_alignment_audit',
        ):
            value = candidate.get(key)
            if isinstance(value, dict) and value:
                normalized[key] = dict(value)
        for key in ('legacy_semantic_contract', 'contradiction_count', 'proxy_dependency_score'):
            value = candidate.get(key)
            if value not in (None, '', [], {}):
                normalized[key] = value
        if allow_legacy_contract_defaults:
            normalized["_legacy_contract_defaults_applied"] = True
        if isinstance(candidate.get('hypothesis_artifact'), dict) and candidate.get('hypothesis_artifact'):
            normalized['hypothesis_artifact'] = dict(candidate.get('hypothesis_artifact') or {})
        elif isinstance(candidate.get('hypothesis_structured'), dict) and candidate.get('hypothesis_structured'):
            normalized['hypothesis_artifact'] = dict(candidate.get('hypothesis_structured') or {})
        for key in (
            'holding_rationale',
            'alpha_half_life',
            'cost_sensitivity_grid',
            'position_model',
            'capacity_assumption',
            'market_regime_assumption',
            'economic_semantics_score',
            'economic_semantics_missing_fields',
            'validation_focus',
            'hypothesis_artifact_id',
        ):
            if candidate.get(key) not in (None, '', [], {}):
                normalized[key] = candidate.get(key)
        description = candidate.get('description')
        if description not in (None, ''):
            normalized['description'] = str(description)
        rationale = candidate.get('rationale')
        if rationale not in (None, ''):
            normalized['rationale'] = str(rationale)
        selection_logic = candidate.get('selection_logic')
        if selection_logic not in (None, '', [], {}):
            if isinstance(selection_logic, list):
                normalized['selection_logic'] = [str(item) for item in selection_logic[:4]]
            else:
                normalized['selection_logic'] = [str(selection_logic)]
        synthesized_confidence_contract = synthesize_confidence_contract(normalized)
        normalized['confidence_contract'] = dict(synthesized_confidence_contract)
        normalized_params['confidence_contract'] = dict(synthesized_confidence_contract)
        return ensure_candidate_semantic_contract(normalized)

    @classmethod
    def _sanitize_expr_for_candidate(cls, expr: Any) -> dict[str, Any]:
        if not isinstance(expr, dict):
            return dict(expr or {}) if isinstance(expr, dict) else {}
        payload = dict(expr)
        indicator = str(payload.get('indicator') or '').strip().lower()
        if indicator:
            field = str(payload.get('field') or 'close').strip().lower() or 'close'
            if field not in {'open', 'high', 'low', 'close', 'volume'}:
                field = 'close'
            payload['field'] = field
        field = str(payload.get('field') or '').strip().lower()
        if field in {'open', 'high', 'low', 'close', 'volume'}:
            payload['field'] = field
        return payload
    @classmethod
    def _sanitize_condition_for_candidate(cls, node: Any) -> dict[str, Any]:
        if not isinstance(node, dict):
            return {}
        if 'all' in node:
            return {'all': [cls._sanitize_condition_for_candidate(item) for item in list(node.get('all') or []) if cls._sanitize_condition_for_candidate(item)]}
        if 'any' in node:
            return {'any': [cls._sanitize_condition_for_candidate(item) for item in list(node.get('any') or []) if cls._sanitize_condition_for_candidate(item)]}
        if 'not' in node:
            child = cls._sanitize_condition_for_candidate(node.get('not'))
            return {'not': child} if child else {}
        op = str(node.get('op') or '').strip().lower()
        left = cls._sanitize_expr_for_candidate(node.get('left') or {})
        right = cls._sanitize_expr_for_candidate(node.get('right') or {})
        left_indicator = str(left.get('indicator') or '').strip().lower()
        right_indicator = str(right.get('indicator') or '').strip().lower()
        if left_indicator == 'volume_ratio' and 'value' not in right and right_indicator != 'volume_ratio':
            right = {'value': 1.0}
        elif left_indicator == 'rsi' and 'value' not in right and right_indicator != 'rsi':
            right = {'value': 60.0 if op in {'gt', 'gte', 'cross_above'} else 40.0}
        elif left_indicator == 'roc' and 'value' not in right and right_indicator != 'roc':
            right = {'value': 0.01 if op in {'gt', 'gte', 'cross_above'} else -0.01}
        elif left_indicator == 'zscore' and 'value' not in right and right_indicator != 'zscore':
            right = {'value': 0.5 if op in {'gt', 'gte', 'cross_above'} else -0.5}
        return {'op': op, 'left': left, 'right': right}

    @classmethod
    def _sanitize_dsl_for_candidate(cls, dsl: dict[str, Any]) -> dict[str, Any]:
        payload = dict(dsl or {})
        payload['entry'] = cls._sanitize_condition_for_candidate(payload.get('entry'))
        payload['exit'] = cls._sanitize_condition_for_candidate(payload.get('exit'))
        return payload

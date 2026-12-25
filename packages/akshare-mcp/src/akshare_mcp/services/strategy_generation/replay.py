"""只重放已保存的实验规格，保留审计计数。"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional
from strategy_factory.api.semantic_contract import normalize_research_task_contract

from ..strategy_spec import StrategySpec

logger = logging.getLogger(__name__)


class ExperimentReplay:
    @staticmethod
    def _l2_hypothesis_replay_enabled() -> bool:
        raw = os.getenv("STRATEGY_FACTORY_L2_HYPOTHESIS_REPLAY_ENABLED")
        if raw is None:
            raw = os.getenv("STRATEGY_FACTORY_L2_REPLAY_ENABLED")
        if raw is None:
            return True
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}

    @classmethod
    def _is_replay_eligible(cls, normalized_task, target_symbols, strategy_type) -> bool:
        requested_targets = set(cls._normalize_code_list(normalized_task.get("target_symbols")))
        if requested_targets and target_symbols and not requested_targets.intersection(target_symbols):
            return False
        allowed_strategy_types = {
            str(item or "").strip().lower()
            for item in list(normalized_task.get("allowed_strategy_types") or [])
            if str(item or "").strip()
        }
        if allowed_strategy_types and strategy_type.strip().lower() not in allowed_strategy_types:
            return False
        return True

    @classmethod
    def _replay_strategy_spec_from_experiment(
        cls,
        row: dict[str, Any],
        *,
        research_task: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySpec]:
        payload = dict(row or {})
        strategy_spec = dict(payload.get("strategy_spec") or {})
        evaluation = dict(payload.get("evaluation") or {})
        replay_contract = dict(strategy_spec.get("replay_contract") or {})
        contract = dict(replay_contract or strategy_spec)
        strategy_type = str(contract.get("strategy_type") or strategy_spec.get("strategy_type") or "").strip()
        if not strategy_type:
            return None
        params = dict(contract.get("params") or {})
        name = str(contract.get("name") or strategy_spec.get("name") or "").strip() or "历史回放候选"
        description = str(
            contract.get("description")
            or strategy_spec.get("description")
            or payload.get("hypothesis")
            or ""
        ).strip()
        target_symbols = cls._normalize_code_list(
            [
                contract.get("target_symbols"),
                strategy_spec.get("target_symbols"),
                evaluation.get("target_symbols"),
            ]
        )
        normalized_task = normalize_research_task_contract(research_task or {})
        if not cls._is_replay_eligible(normalized_task, target_symbols, strategy_type):
            return None
        hypothesis_artifact = dict(
            contract.get("hypothesis_artifact")
            or strategy_spec.get("hypothesis_artifact")
            or evaluation.get("hypothesis_artifact")
            or {}
        )
        metadata = {
            "generator_type": "hypothesis_replay",
            "hypothesis": str(
                hypothesis_artifact.get("alpha_hypothesis")
                or payload.get("hypothesis")
                or description
                or name
            ).strip(),
            "holding_horizon": dict(contract.get("holding_horizon") or {}),
            "trade_plan": dict(contract.get("trade_plan") or {}),
            "risk_rules": dict(contract.get("risk_rules") or {}),
            "position_sizing": dict(contract.get("position_sizing") or {}),
            "execution_notes": contract.get("execution_notes"),
            "rebalance_rule": dict(contract.get("rebalance_rule") or {}),
            "portfolio_spec": dict(contract.get("portfolio_spec") or {}),
            "execution_assumptions": dict(contract.get("execution_assumptions") or {}),
            "validation_profile": dict(contract.get("validation_profile") or {}),
            "targeting_policy": dict(contract.get("targeting_policy") or {}),
            "constraint_check": dict(contract.get("constraint_check") or {}),
            "target_symbols": list(target_symbols),
            "stock_pool": dict(contract.get("stock_pool") or {}),
            "selection_logic": list(contract.get("selection_logic") or []),
            "research_task": dict(contract.get("research_task") or strategy_spec.get("research_task") or normalized_task),
            "event_context": dict(contract.get("event_context") or strategy_spec.get("event_context") or {}),
            "hypothesis_artifact": hypothesis_artifact,
            "hypothesis_lowering_audit": dict(
                contract.get("hypothesis_lowering_audit")
                or evaluation.get("hypothesis_lowering_audit")
                or {}
            ),
            "holding_rationale": hypothesis_artifact.get("holding_rationale"),
            "alpha_half_life": hypothesis_artifact.get("alpha_half_life"),
            "cost_sensitivity_grid": hypothesis_artifact.get("cost_sensitivity_grid"),
            "position_model": hypothesis_artifact.get("position_model"),
            "capacity_assumption": hypothesis_artifact.get("capacity_assumption"),
            "market_regime_assumption": hypothesis_artifact.get("market_regime_assumption"),
            "economic_semantics_score": hypothesis_artifact.get("economic_semantics_score"),
            "economic_semantics_missing_fields": list(
                hypothesis_artifact.get("economic_semantics_missing_fields") or []
            ),
            "validation_focus": (
                hypothesis_artifact.get("validation_focus")
                or dict(contract.get("validation_profile") or {}).get("validation_focus")
            ),
            "replay_source": {
                "experiment_id": payload.get("experiment_id"),
                "generator_type": payload.get("generator_type"),
                "status": payload.get("status"),
                "source": payload.get("source"),
            },
            "committee_review": dict(evaluation.get("committee_review") or {}),
            "llm_analysis": dict(evaluation.get("llm_analysis") or {}),
            "llm_research_context": dict(evaluation.get("llm_research_context") or {}),
            "source_candidate": {
                "name": name,
                "description": description,
                "strategy_type": strategy_type,
                "params": dict(params),
                "target_symbols": list(target_symbols),
                "stock_pool": dict(contract.get("stock_pool") or {}),
                "selection_logic": list(contract.get("selection_logic") or []),
                "research_task": dict(contract.get("research_task") or strategy_spec.get("research_task") or normalized_task),
                "event_context": dict(contract.get("event_context") or strategy_spec.get("event_context") or {}),
                "hypothesis_artifact": hypothesis_artifact,
            },
        }
        tags = list(
            dict.fromkeys(
                [
                    "hypothesis_replay",
                    *(list(contract.get("tags") or strategy_spec.get("tags") or [])[:8]),
                ]
            )
        )
        return StrategySpec(
            strategy_type=strategy_type,
            params=params,
            name=name,
            description=description,
            tags=tags,
            metadata=metadata,
        )

    async def replay_persisted_specs(
        self,
        db,
        *,
        limit: int = 3,
        snapshot: Optional[dict[str, Any]] = None,
        parent_strategies: Optional[list[dict[str, Any]]] = None,
        research_task: Optional[dict[str, Any]] = None,
        trigger_reason: str = "provider_health_blocked",
    ) -> dict[str, Any]:
        del snapshot
        if not self._l2_hypothesis_replay_enabled() or not hasattr(db, "list_strategy_generation_experiments"):
            return {
                "specs": [],
                "report": {
                    "status": "disabled",
                    "trigger_reason": trigger_reason,
                    "selected_count": 0,
                },
            }

        requested_limit = max(1, min(int(limit or 3), 10))
        rows: list[dict[str, Any]] = []
        for parent in list(parent_strategies or [])[:3]:
            parent_id = str((parent or {}).get("id") or "").strip()
            if not parent_id:
                continue
            try:
                rows.extend(
                    await db.list_strategy_generation_experiments(
                        parent_strategy_id=parent_id,
                        limit=max(6, requested_limit * 4),
                    )
                )
            except Exception as exc:
                logger.warning(
                    "LLMProxyStrategyGenerator: replay experiment lookup failed for %s: %s",
                    parent_id,
                    exc,
                )
        replay_specs: list[tuple[tuple[float, int, int], StrategySpec, dict[str, Any]]] = []
        seen_ids: set[str] = set()
        for row in rows:
            row_payload = dict(row or {})
            experiment_id = str(row_payload.get("experiment_id") or "").strip()
            if experiment_id and experiment_id in seen_ids:
                continue
            if experiment_id:
                seen_ids.add(experiment_id)
            spec = self._replay_strategy_spec_from_experiment(row_payload, research_task=research_task)
            if spec is None:
                continue
            evaluation = dict(row_payload.get("evaluation") or {})
            review = dict(evaluation.get("committee_review") or {})
            decision = str(review.get("decision") or "").strip().lower()
            status = str(row_payload.get("status") or "").strip().lower()
            decision_rank = {
                "accept": 4,
                "accepted": 4,
                "revise": 3,
                "retry": 2,
                "generated": 2,
                "review": 1,
                "reject": 0,
                "rejected": 0,
            }.get(decision, 1 if status in {"generated", "accepted"} else 0)
            try:
                score = float(review.get("final_score") or 0.0)
            except Exception:
                score = 0.0
            target_symbols = set(self._normalize_code_list(spec.metadata.get("target_symbols")))
            requested_targets = set(
                self._normalize_code_list((research_task or {}).get("target_symbols"))
            )
            overlap = len(target_symbols.intersection(requested_targets)) if requested_targets else 0
            replay_specs.append(((score, overlap, decision_rank), spec, row_payload))

        replay_specs.sort(key=lambda item: item[0], reverse=True)
        deduped_specs = self._dedupe_specs([item[1] for item in replay_specs])
        selected_specs = deduped_specs[:requested_limit]
        selected_ids: list[str] = []
        selected_status_counts: dict[str, int] = {}
        for _rank, _spec, row_payload in replay_specs:
            if len(selected_ids) >= len(selected_specs):
                break
            candidate_key = (
                str(_spec.strategy_type or ""),
                json.dumps(_spec.params or {}, sort_keys=True, ensure_ascii=False, default=str),
            )
            if candidate_key not in {
                (
                    str(spec.strategy_type or ""),
                    json.dumps(spec.params or {}, sort_keys=True, ensure_ascii=False, default=str),
                )
                for spec in selected_specs
            }:
                continue
            experiment_id = str(row_payload.get("experiment_id") or "").strip()
            if experiment_id:
                selected_ids.append(experiment_id)
            status = str(row_payload.get("status") or "unknown").strip().lower() or "unknown"
            selected_status_counts[status] = selected_status_counts.get(status, 0) + 1

        return {
            "specs": selected_specs,
            "report": {
                "status": "succeeded" if selected_specs else "empty",
                "trigger_reason": trigger_reason,
                "available_count": len(replay_specs),
                "selected_count": len(selected_specs),
                "experiment_ids": selected_ids,
                "status_counts": selected_status_counts,
            },
        }

"""Observation and live-review actions available to the transition coordinator."""

from __future__ import annotations

import logging
from typing import Any, Optional

from ...contracts.dependencies import RuntimeProviders
from ...contracts.factory import IncubationGateway
from ...infrastructure.runtime_adapters import IncubationGatewayImpl
from .._runtime_toggles import (
    diagnostic_observation_ttl_days as _diagnostic_observation_ttl_days,
)
from ..trade_prediction_promotion_gate import evaluate_trade_prediction_promotion_gate
from .repository import optional_call

logger = logging.getLogger(__name__)


class ObservationActions:
    """Call only the requested observation and review providers."""

    def __init__(self, *, providers: RuntimeProviders, gateway: IncubationGateway | None = None):
        self.providers = providers
        self._gateway = gateway

    def gateway(self) -> IncubationGateway:
        if self._gateway is None:
            service = self.providers.strategy_incubation_service_factory
            pipeline = self.providers.strategy_incubation_pipeline_service_factory
            self._gateway = IncubationGatewayImpl(
                service() if service is not None else None,
                pipeline() if pipeline is not None else None,
            )
        return self._gateway

    async def enqueue_paper_observation(
        self,
        db,
        strategy: dict,
        snapshot: dict,
    ) -> dict:
        paper_account_id = None
        paper_account_status = None
        handoff_warning = None
        incubation_gateway = self.gateway()

        try:
            binding = await incubation_gateway.ensure_account(
                db,
                strategy,
                source_run_id=snapshot.get("date"),
                stage="paper",
            )
            paper_account_id = (
                (binding or {}).get("account_id")
                or (binding or {}).get("id")
                or ((binding or {}).get("account") or {}).get("id")
                or ((binding or {}).get("account") or {}).get("account_id")
                or ((binding or {}).get("binding") or {}).get("account_id")
                or ((binding or {}).get("binding") or {}).get("id")
            )
            if paper_account_id:
                updated = await optional_call(
                    db,
                    "update_paper_account_status",
                    paper_account_id,
                    "active",
                    stage="paper",
                    promotion_candidate=False,
                )
                paper_account_status = (updated or {}).get("status") if isinstance(updated, dict) else "active"
        except Exception as exc:
            handoff_warning = "paper_observation_account_unavailable"
            logger.warning(
                "StrategyFactory: ensure paper observation account failed for %s: %s", strategy.get("id"), exc
            )

        paper_lane_ready = bool(paper_account_id)
        if not paper_lane_ready and not handoff_warning:
            handoff_warning = "paper_observation_account_unavailable"
        return {
            "paper_lane_ready": paper_lane_ready,
            "paper_account_id": paper_account_id,
            "paper_account_status": paper_account_status or ("active" if paper_account_id else None),
            "incubation_factory_required": True,
            "paper_observation_backlog_status": "queued" if paper_lane_ready else "handoff_failed",
            "paper_observation_handoff_warning": handoff_warning,
        }

    async def enqueue_diagnostic_observation(
        self,
        db,
        strategy: dict,
        snapshot: dict,
    ) -> dict:
        diagnostic_account_id = None
        diagnostic_account_status = None
        incubation_gateway = self.gateway()
        trace = dict(strategy.get("_closure_trace") or {})
        trace.update(
            {
                "admission_layer": "diagnostic",
                "diagnostic_observation": True,
                "diagnostic_reason": strategy.get("diagnostic_reason") or trace.get("diagnostic_reason"),
                "diagnostic_reason_code": strategy.get("diagnostic_reason_code")
                or trace.get("diagnostic_reason_code")
                or strategy.get("diagnostic_reason")
                or trace.get("diagnostic_reason"),
                "diagnostic_fingerprint": strategy.get("diagnostic_fingerprint")
                or trace.get("diagnostic_fingerprint")
                or dict(strategy.get("params") or {}).get("diagnostic_fingerprint"),
                "diagnostic_guard": strategy.get("diagnostic_guard")
                or trace.get("diagnostic_guard")
                or dict(strategy.get("params") or {}).get("diagnostic_guard"),
                "diagnostic_ttl_days": strategy.get("diagnostic_ttl_days")
                or trace.get("diagnostic_ttl_days")
                or _diagnostic_observation_ttl_days(),
                "source_lane": "diagnostic_observation",
            }
        )
        strategy = {
            **dict(strategy or {}),
            "_closure_trace": trace,
        }

        try:
            binding = await incubation_gateway.ensure_account(
                db,
                strategy,
                source_run_id=snapshot.get("date"),
                stage="diagnostic",
            )
            diagnostic_account_id = ((binding or {}).get("account") or {}).get("id") or (
                (binding or {}).get("binding") or {}
            ).get("account_id")
            if diagnostic_account_id:
                updated = await optional_call(
                    db,
                    "update_paper_account_status",
                    diagnostic_account_id,
                    "active",
                    stage="diagnostic",
                    promotion_candidate=False,
                )
                diagnostic_account_status = (
                    (updated or {}).get("status") if isinstance(updated, dict) else "active"
                )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: ensure diagnostic observation account failed for %s: %s", strategy.get("id"), exc
            )

        return {
            "diagnostic_observation": True,
            "diagnostic_lane_ready": bool(diagnostic_account_id),
            "diagnostic_account_id": diagnostic_account_id,
            "diagnostic_account_status": diagnostic_account_status
            or ("active" if diagnostic_account_id else None),
            "diagnostic_fingerprint": trace.get("diagnostic_fingerprint"),
            "diagnostic_guard": trace.get("diagnostic_guard"),
            "diagnostic_reason": trace.get("diagnostic_reason"),
            "diagnostic_reason_code": trace.get("diagnostic_reason_code"),
            "diagnostic_ttl_days": trace.get("diagnostic_ttl_days"),
            "admission_layer": "diagnostic",
        }

    async def enqueue_live_ready_review(
        self,
        db,
        strategy: dict,
        snapshot: dict,
        gate: dict,
        trace_context: Optional[dict[str, Any]] = None,
    ) -> dict:
        review_account_id = None
        runtime_control = None
        promotion_review = None
        trade_prediction_gate: dict[str, Any] = {}
        incubation_gateway = self.gateway()

        try:
            binding = await incubation_gateway.ensure_account(
                db,
                strategy,
                source_run_id=snapshot.get("date"),
                stage="candidate",
            )
            review_account_id = ((binding or {}).get("account") or {}).get("id") or (
                (binding or {}).get("binding") or {}
            ).get("account_id")
            if review_account_id:
                await optional_call(
                    db,
                    "update_paper_account_status",
                    review_account_id,
                    "active",
                    stage="candidate",
                    promotion_candidate=True,
                )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: ensure live-ready paper account failed for %s: %s", strategy.get("id"), exc
            )

        try:
            factory = self.providers.strategy_runtime_control_service
            if factory is None:
                raise RuntimeError("missing_provider=strategy_runtime_control_service")
            runtime_control = await factory().set_control(
                db,
                strategy,
                control_mode="monitor",
                source="strategy_factory_live_ready_review",
                reason="live_candidate_ready_submission",
                trigger_event_type="factory_live_ready_submission",
                action_summary={
                    "submission_lane": "live_ready_review",
                    "direct_trade_candidate": bool(gate.get("live_candidate_ready")),
                },
                metadata={
                    "submission_lane": "live_ready_review",
                    "snapshot_date": snapshot.get("date"),
                    "admission_stage": gate.get("admission_stage"),
                    "incubation_pass_mode": gate.get("incubation_pass_mode"),
                },
                apply_runtime_changes=True,
            )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: set live-ready runtime control failed for %s: %s", strategy.get("id"), exc
            )

        try:
            params = dict((strategy or {}).get("params") or {})
            contract = dict(params.get("trade_prediction_contract") or {})
            stock_code = (
                contract.get("stock_code") or params.get("stock_code") or (strategy or {}).get("stock_code")
            )
            trade_prediction_gate = await evaluate_trade_prediction_promotion_gate(
                db,
                strategy_id=str((strategy or {}).get("id") or "").strip() or None,
                stock_code=str(stock_code or "").strip() or None,
            )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: trade prediction promotion gate failed for %s: %s", strategy.get("id"), exc
            )
            trade_prediction_gate = {
                "object": "strategy_factory.trade_prediction_promotion_gate",
                "enabled": False,
                "diagnostic_only": True,
                "passed": True,
                "diagnostic_passed": False,
                "hard_block": False,
                "degraded": True,
                "error": str(exc),
                "reasons": ["trade_prediction_gate_error"],
            }

        promotion_auto_apply = not bool(trade_prediction_gate.get("hard_block"))
        try:
            factory = self.providers.strategy_promotion_pipeline_service
            if factory is None:
                raise RuntimeError("missing_provider=strategy_promotion_pipeline_service")
            promotion_review = await factory().review(
                db,
                strategy,
                source="strategy_factory_live_ready_review",
                auto_apply=promotion_auto_apply,
            )
        except Exception as exc:
            logger.warning(
                "StrategyFactory: trigger live-ready promotion review failed for %s: %s", strategy.get("id"), exc
            )

        review_payload = dict((promotion_review or {}).get("review") or {})
        applied_transition = dict((promotion_review or {}).get("applied_transition") or {})
        applied_status = str(applied_transition.get("to") or "").strip().lower()
        if bool(trade_prediction_gate.get("hard_block")) and applied_status:
            applied_transition = {}
            applied_status = ""
        action_audit: dict[str, Any] = {}
        if applied_status:
            action_audit["final_status"] = applied_status
            action_audit["pool_admission_applied"] = applied_status == "listed"
            action_audit["promotion_applied_transition"] = applied_transition
        if applied_status == "listed":
            action_audit.update(
                {
                    "submission_action": {
                        "type": "pool_admission",
                        "trigger_reason": "live_candidate_ready_pool_admission",
                        "gaps": [],
                        "fallback_conditions": ["return_to_runtime_review_if_post_admission_controls_fail"],
                        "next_step": None,
                        "submission_lane": "live_ready_review",
                        "final_status": applied_status,
                        "completed": True,
                    },
                    "submission_action_type": "pool_admission",
                    "submission_action_trigger": "live_candidate_ready_pool_admission",
                    "submission_action_gaps": [],
                    "submission_action_fallback_conditions": [
                        "return_to_runtime_review_if_post_admission_controls_fail"
                    ],
                    "submission_action_next_step": None,
                    "submission_action_completed": True,
                }
            )
        return {
            "live_review_ready": bool(review_account_id or runtime_control or review_payload),
            "paper_account_id": review_account_id,
            "live_review_account_id": review_account_id,
            "runtime_control_mode": (runtime_control or {}).get("control_mode"),
            "runtime_control_status": (runtime_control or {}).get("status"),
            "promotion_review_id": review_payload.get("id"),
            "promotion_review_status": review_payload.get("status"),
            "promotion_review_recommendation": review_payload.get("recommendation"),
            "promotion_review_score": review_payload.get("score"),
            "trade_prediction_promotion_gate": trade_prediction_gate,
            "trade_prediction_promotion_gate_enabled": bool(trade_prediction_gate.get("enabled")),
            "trade_prediction_promotion_gate_hard_block": bool(trade_prediction_gate.get("hard_block")),
            "trade_prediction_promotion_gate_reasons": list(trade_prediction_gate.get("reasons") or []),
            **action_audit,
        }

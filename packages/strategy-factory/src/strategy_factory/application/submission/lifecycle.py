"""Refresh or apply the selected action. Read-only decisions only produce a preview."""

from __future__ import annotations

from typing import Any, Optional

from ...contracts.submission import SubmissionExecutionOptions
from ..services.lifecycle_coordinator import StrategyLifecycleCoordinator
from .audit import apply_action_audit
from .recording import ExperimentRecorder


class SubmissionLifecycle:
    """Choose between refresh and new admission, applying exactly one lane."""

    def __init__(self, transitions: StrategyLifecycleCoordinator, recording: ExperimentRecorder):
        self.transitions = transitions
        self.recording = recording

    async def handle_existing_refresh(
        self,
        *,
        strategy_id: str,
        name: str,
        candidate: dict[str, Any],
        gate: dict[str, Any],
        quality_report: dict[str, Any],
        backtest_metrics: Optional[dict[str, Any]],
        snapshot: dict[str, Any],
        validation_report: Optional[dict[str, Any]],
        risk_report: Optional[dict[str, Any]],
        db: Any,
        existing_status: str,
        submission_lane: str,
        submission_action: Optional[dict[str, Any]],
        options: SubmissionExecutionOptions,
    ) -> dict[str, Any]:
        if options.read_only:
            apply_action_audit(
                quality_report,
                final_status=existing_status,
                submission_lane=submission_lane,
                submission_audit=dict(submission_action or {}),
            )
            return {
                "refreshed_existing": True,
                "reused_existing_strategy_id": strategy_id,
                "existing_status": existing_status,
                "submission_lane": submission_lane,
                "final_status": existing_status,
                "read_only": True,
                **dict(submission_action or {}),
            }
        return await self._refresh(
            strategy_id,
            name,
            candidate,
            gate,
            quality_report,
            backtest_metrics,
            snapshot,
            validation_report,
            risk_report,
            db,
            existing_status=existing_status,
            submission_lane=submission_lane,
            submission_action=submission_action,
        )

    async def handle_new_candidate(
        self,
        *,
        strategy_id: str,
        name: str,
        candidate: dict[str, Any],
        data: dict[str, Any],
        gate: dict[str, Any],
        quality_report: dict[str, Any],
        backtest_metrics: Optional[dict[str, Any]],
        snapshot: dict[str, Any],
        validation_report: Optional[dict[str, Any]],
        risk_report: Optional[dict[str, Any]],
        db: Any,
        submission_lane: str,
        submission_action: Optional[dict[str, Any]],
        options: SubmissionExecutionOptions,
    ) -> dict[str, Any]:
        if options.read_only:
            final_status = str((submission_action or {}).get("final_status") or "submitted")
            audit = dict(submission_action or {})
            apply_action_audit(
                quality_report,
                final_status=final_status,
                submission_lane=submission_lane,
                submission_audit={
                    **audit,
                    "submission_action_completed": False,
                    "diagnostic_only": True,
                },
            )
            return {
                "submission_lane": submission_lane,
                "final_status": final_status,
                "submission_action": dict(audit.get("submission_action") or {}),
                "submission_action_type": audit.get("submission_action_type"),
                "submission_action_trigger": audit.get("submission_action_trigger"),
                "submission_action_gaps": list(audit.get("submission_action_gaps") or []),
                "submission_action_fallback_conditions": list(
                    audit.get("submission_action_fallback_conditions") or []
                ),
                "submission_action_next_step": audit.get("submission_action_next_step"),
                "submission_action_completed": False,
                "diagnostic_only": True,
                "read_only": True,
            }

        return await self._admit(
            strategy_id,
            name,
            candidate,
            data,
            gate,
            quality_report,
            backtest_metrics,
            snapshot,
            validation_report,
            risk_report,
            db,
            submission_lane,
            submission_action,
        )

    async def _refresh(
        self,
        strategy_id: str,
        name: str,
        candidate: dict,
        gate: dict,
        quality_report: dict,
        backtest_metrics: Optional[dict],
        snapshot: dict,
        validation_report: Optional[dict],
        risk_report: Optional[dict],
        db,
        *,
        existing_status: str,
        submission_lane: str,
        submission_action: Optional[dict[str, Any]] = None,
    ) -> dict:
        """复用已有策略时，仅刷新质量报告与实验留痕。"""
        apply_action_audit(
            quality_report,
            final_status=existing_status,
            submission_lane=submission_lane,
            submission_audit=dict(submission_action or {}),
        )
        await self.recording.record_experiment(
            db,
            candidate,
            strategy_id,
            name,
            snapshot,
            gate,
            "accepted" if gate.get("passed") else "rejected",
            validation_report,
            risk_report,
            quality_report,
            backtest_metrics,
            None,
        )
        return {
            "refreshed_existing": True,
            "reused_existing_strategy_id": strategy_id,
            "existing_status": existing_status,
            "submission_lane": submission_lane,
            "final_status": existing_status,
            **dict(submission_action or {}),
        }

    async def _admit(
        self,
        strategy_id: str,
        name: str,
        candidate: dict,
        data: dict,
        gate: dict,
        quality_report: dict,
        backtest_metrics: Optional[dict],
        snapshot: dict,
        validation_report: Optional[dict],
        risk_report: Optional[dict],
        db,
        submission_lane: str,
        submission_action: Optional[dict[str, Any]] = None,
    ) -> dict:
        """质检通过后的生命周期动作统一交给 coordinator 编排。"""
        from ..services.lifecycle_coordinator import LifecycleTransitionRequest

        incubation_budget = dict(candidate.get("incubation_budget") or {})
        incubation_budget_track = str(incubation_budget.get("track") or "formal_incubation").strip().lower()
        lifecycle_result = await self.transitions.execute(
            db,
            LifecycleTransitionRequest(
                strategy_id=strategy_id,
                name=name,
                candidate=candidate,
                data=data,
                gate=gate,
                quality_report=quality_report,
                snapshot=snapshot,
                submission_lane=submission_lane,
                submission_action=dict(submission_action or {}),
                backtest_metrics=backtest_metrics,
                validation_report=validation_report,
                risk_report=risk_report,
                factory_run_id=candidate.get("factory_run_id") or snapshot.get("factory_run_id"),
                trace_id=candidate.get("trace_id"),
                correlation_id=(
                    candidate.get("correlation_id") or candidate.get("trace_id") or snapshot.get("correlation_id")
                ),
                parent_task_run_id=candidate.get("task_run_id")
                or dict(candidate.get("params") or {}).get("task_run_id"),
                source_action="strategy_factory_submit",
                snapshot_date=snapshot.get("date"),
                quality_gate_summary=dict(quality_report.get("summary") or {}),
            ),
        )
        lifecycle_payload = lifecycle_result.to_dict()
        incubation_binding = lifecycle_payload.get("incubation_binding")
        incubation_pipeline = lifecycle_payload.get("incubation_pipeline")
        vector_profile = lifecycle_payload.get("vector_profile")
        vector_audit = dict(lifecycle_payload.get("vector_audit") or {})
        live_review_action = dict(lifecycle_payload.get("live_review_action") or {})
        paper_action = dict(lifecycle_payload.get("paper_action") or {})
        diagnostic_action = dict(lifecycle_payload.get("diagnostic_action") or {})
        action_audit = {
            **dict(submission_action or {}),
            **dict(lifecycle_payload.get("action_audit") or {}),
        }
        final_status = str(lifecycle_payload.get("final_status") or "rejected")

        apply_action_audit(
            quality_report,
            final_status=final_status,
            submission_lane=submission_lane,
            submission_audit=action_audit,
        )

        if gate.get("passed"):
            await self.recording.record_experiment(
                db,
                candidate,
                strategy_id,
                name,
                snapshot,
                gate,
                "accepted",
                validation_report,
                risk_report,
                quality_report,
                backtest_metrics,
                incubation_pipeline,
            )
        else:
            await self.recording.record_experiment(
                db,
                candidate,
                strategy_id,
                name,
                snapshot,
                gate,
                "rejected",
                validation_report,
                risk_report,
                quality_report,
                backtest_metrics,
                None,
            )

        return {
            "incubation_account_id": ((incubation_binding or {}).get("account") or {}).get("id"),
            "incubation_pipeline_stage": ((incubation_pipeline or {}).get("snapshot") or {}).get("pipeline_stage"),
            "incubation_pipeline_status": ((incubation_pipeline or {}).get("snapshot") or {}).get(
                "pipeline_status"
            ),
            "incubation_readiness_score": ((incubation_pipeline or {}).get("snapshot") or {}).get(
                "readiness_score"
            ),
            "incubation_task_run_id": (incubation_pipeline or {}).get("task_run_id"),
            "incubation_budget_track": incubation_budget_track,
            "incubation_budget_rank": incubation_budget.get("rank"),
            "incubation_budget_priority_score": incubation_budget.get("priority_score"),
            "submission_lane": submission_lane,
            "vector_profile_id": (vector_profile or {}).get("id"),
            "vector_backend": (vector_profile or {}).get("backend"),
            "vector_backend_requested": (vector_audit or {}).get("backend_requested"),
            "vector_backend_used": (vector_audit or {}).get("backend_used"),
            "vector_fallback_used": (vector_audit or {}).get("fallback_used"),
            "vector_fallback_reason": (vector_audit or {}).get("fallback_reason"),
            "vector_latency_ms": (vector_audit or {}).get("latency_ms"),
            "execution_audit_snapshot_id": lifecycle_payload.get("execution_audit_snapshot_id"),
            "correlation_id": lifecycle_payload.get("correlation_id"),
            "trace_id": lifecycle_payload.get("trace_id"),
            "factory_run_id": lifecycle_payload.get("factory_run_id"),
            "parent_task_run_id": lifecycle_payload.get("parent_task_run_id"),
            "lifecycle_task_run_id": ((lifecycle_payload.get("lifecycle_task_run") or {}).get("id")),
            "lifecycle_transition_steps": lifecycle_payload.get("steps") or [],
            **paper_action,
            **diagnostic_action,
            **live_review_action,
            **action_audit,
            "final_status": final_status,
        }

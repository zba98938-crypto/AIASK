"""Lifecycle queries, presentation and state transitions."""

from .closure_review import ClosureReviewDto, build_closure_review
from .common import evaluate_cross_regime_skill, metric_bucket_value
from .confidence import (
    EXECUTION_FILLED_ORDER_STRONG,
    EXECUTION_FILLED_ORDER_WEAK,
    EXECUTION_NAV_CONVERSION_STRONG,
    EXECUTION_NAV_CONVERSION_WEAK,
    EXECUTION_NAV_RETURN_STRONG,
    EXECUTION_SIGNAL_TO_FILL_STRONG,
    EXECUTION_SIGNAL_TO_FILL_WEAK,
    EXPECTED_FORWARD_DAYS,
    SIGNAL_QUALITY_OVERLAP_FACTORS,
    SIGNAL_QUALITY_PRIMARY_DEFAULT,
    evaluate_confidence_contract,
    evaluate_execution_audit_gate,
)
from .execution_audit_snapshot import (
    ExecutionAuditSnapshot,
    ExecutionAuditVerdict,
    build_execution_audit_snapshot_id,
    build_execution_audit_snapshot_payload,
    snapshot_verdict_payload,
    utc_now_iso,
    with_execution_audit_snapshot_metadata,
)
from .execution_quality import (
    build_execution_quality,
    derive_signal_quality,
    resolve_signal_quality_horizons,
)
from .incubation import (
    get_latest_quality_report,
    list_quality_reports,
    resolve_incubation_action_plan,
    resolve_incubation_pipeline_stage,
)
from .overview import (
    PAPER_NAV_PROMOTION_FLOOR,
    apply_paper_promotion_gate,
    build_incubation_overview,
)
from .presentation import (
    build_favorite_state,
    build_owner_state,
    build_paper_session_state,
    build_strategy_presentation,
    is_admin_actor,
    is_personal_strategy,
    normalize_actor_roles,
)
from .state_machine import (
    LIFECYCLE_TRANSITIONS,
    normalize_status_alias,
    update_status,
    validate_transition,
)

__all__ = [
    "ClosureReviewDto",
    "EXECUTION_FILLED_ORDER_STRONG",
    "EXECUTION_FILLED_ORDER_WEAK",
    "EXECUTION_NAV_CONVERSION_STRONG",
    "EXECUTION_NAV_CONVERSION_WEAK",
    "EXECUTION_NAV_RETURN_STRONG",
    "EXECUTION_SIGNAL_TO_FILL_STRONG",
    "EXECUTION_SIGNAL_TO_FILL_WEAK",
    "EXPECTED_FORWARD_DAYS",
    "ExecutionAuditSnapshot",
    "ExecutionAuditVerdict",
    "LIFECYCLE_TRANSITIONS",
    "PAPER_NAV_PROMOTION_FLOOR",
    "SIGNAL_QUALITY_OVERLAP_FACTORS",
    "SIGNAL_QUALITY_PRIMARY_DEFAULT",
    "apply_paper_promotion_gate",
    "build_closure_review",
    "build_execution_audit_snapshot_id",
    "build_execution_audit_snapshot_payload",
    "build_execution_quality",
    "build_favorite_state",
    "build_incubation_overview",
    "build_owner_state",
    "build_paper_session_state",
    "build_strategy_presentation",
    "derive_signal_quality",
    "evaluate_confidence_contract",
    "evaluate_cross_regime_skill",
    "evaluate_execution_audit_gate",
    "get_latest_quality_report",
    "is_admin_actor",
    "is_personal_strategy",
    "list_quality_reports",
    "normalize_actor_roles",
    "metric_bucket_value",
    "normalize_status_alias",
    "resolve_incubation_action_plan",
    "resolve_incubation_pipeline_stage",
    "resolve_signal_quality_horizons",
    "snapshot_verdict_payload",
    "update_status",
    "utc_now_iso",
    "validate_transition",
    "with_execution_audit_snapshot_metadata",
]

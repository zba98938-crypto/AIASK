"""Strategy lifecycle handlers and compatibility helpers."""

from .handlers import _lifecycle_scan as _lifecycle_scan
from .handlers import _run_quality_gate as _run_quality_gate
from .handlers import (
    handle_closure_review,
    handle_execution_audit_acceptance,
    handle_execution_audit_verification,
    handle_factory_dispatch_run,
    handle_factory_dispatch_status,
    handle_factory_run_detail,
    handle_factory_run_once,
    handle_factory_run_topn,
    handle_factory_runs,
    handle_factory_status,
    handle_factory_topn_latest,
    handle_incubation_overview,
    handle_lifecycle_scan,
    handle_review_report_recheck,
    handle_submission_replay,
    handle_submit,
    lifecycle_scan,
    run_quality_gate,
)

__all__ = [
    "handle_closure_review",
    "handle_execution_audit_acceptance",
    "handle_execution_audit_verification",
    "handle_factory_dispatch_run",
    "handle_factory_dispatch_status",
    "handle_factory_run_detail",
    "handle_factory_run_once",
    "handle_factory_run_topn",
    "handle_factory_runs",
    "handle_factory_status",
    "handle_factory_topn_latest",
    "handle_incubation_overview",
    "handle_lifecycle_scan",
    "handle_review_report_recheck",
    "handle_submission_replay",
    "handle_submit",
    "lifecycle_scan",
    "run_quality_gate",
]

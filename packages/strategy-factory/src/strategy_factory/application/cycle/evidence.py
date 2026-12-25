"""Independent tradeability certificates from raw candidate evidence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from ..tradeability_gate import build_a_share_tradeability_profile, build_tradeability_certificate
from .state import CycleState


def certify_candidates(
    state: CycleState,
    candidates: list[dict[str, Any]],
    now: Callable[[], datetime],
) -> None:
    snapshot = state.snapshot
    results = state.results
    # Legacy quality/backtest/submission gates remain candidate screens.
    # These certificates are separate and hash-bound; an LLM, legacy
    # backtest pass, or successful submission cannot grant certification.
    snapshot_binding = snapshot.get("tradeability_data_snapshot")
    if not isinstance(snapshot_binding, dict):
        snapshot_binding = {}
    tradeability_certificates: list[dict[str, Any]] = []
    raw_backtest_evidence_count = 0
    raw_paper_evidence_count = 0
    for candidate in candidates:
        if isinstance(candidate.get("tradeability_backtest_evidence"), dict):
            raw_backtest_evidence_count += 1
        if isinstance(candidate.get("tradeability_paper_evidence"), dict):
            raw_paper_evidence_count += 1
        profile = candidate.get("tradeability_profile")
        if not isinstance(profile, dict):
            profile = build_a_share_tradeability_profile(candidate)
        certificate = build_tradeability_certificate(
            candidate,
            profile=profile,
            data_snapshot=snapshot_binding,
            backtest_evidence=(
                candidate.get("tradeability_backtest_evidence")
                if isinstance(candidate.get("tradeability_backtest_evidence"), dict)
                else None
            ),
            paper_evidence=(
                candidate.get("tradeability_paper_evidence")
                if isinstance(candidate.get("tradeability_paper_evidence"), dict)
                else None
            ),
            issued_at=now().isoformat(),
        )
        tradeability_certificates.append(certificate)
    results["tradeability_certificates"] = tradeability_certificates
    tradeability_status_counts: dict[str, int] = {}
    for certificate in tradeability_certificates:
        status = str(certificate.get("status") or "research_only")
        tradeability_status_counts[status] = tradeability_status_counts.get(status, 0) + 1
    results["tradeability_certification"] = {
        "certificate_count": len(tradeability_certificates),
        "status_counts": tradeability_status_counts,
        "reason_counts": {
            reason: sum(
                1
                for certificate in tradeability_certificates
                if reason in list(certificate.get("reason_codes") or [])
            )
            for reason in sorted(
                {
                    reason
                    for certificate in tradeability_certificates
                    for reason in list(certificate.get("reason_codes") or [])
                }
            )
        },
        "raw_backtest_evidence_count": raw_backtest_evidence_count,
        "raw_paper_evidence_count": raw_paper_evidence_count,
        "data_snapshot_bound": bool(
            snapshot_binding.get("snapshot_hash") or snapshot_binding.get("content_hash")
        ),
        "evidence_generation": "candidate_payload_only",
        "backtest_candidate_count": tradeability_status_counts.get("backtest_candidate", 0),
        "paper_trial_count": tradeability_status_counts.get("paper_trial", 0),
        "paper_validated_count": tradeability_status_counts.get("paper_validated", 0),
        "rejected_count": tradeability_status_counts.get("rejected", 0),
        "legacy_backtest_or_submission_pass_is_certification": False,
        "certificate_only_no_strategy_promotion": True,
        "live_trading_enabled": False,
    }

"""Contracts observable at the strategy factory's phase boundaries."""
from __future__ import annotations

import pytest

from strategy_factory.application.futures_calendar_research import FuturesCalendarResearchAdapter
from strategy_factory.application.quality_gates import gate_1_fast_screen
from strategy_factory.application.semantic_contract import audit_candidate_semantic_contract
from strategy_factory.contracts.governance_plane_contract import build_governance_plane_artifact


def test_calendar_curve_preserves_month_rollover_and_trading_day_order(tmp_path):
    path = tmp_path / "curve with spaces.csv"
    header = [f"spread_{i}_{i + 1}" for i in range(1, 12)]
    path.write_text(
        "trading_date,price_01,contract_01," + ",".join(header) + "\n"
        + "2025-01-02,300,sc2501" + ",2" * 11 + "\n"
        + "2024-12-31,280, SC2412 " + ",1" * 11 + "\n",
        encoding="utf-8",
    )
    frame = FuturesCalendarResearchAdapter.load_curve_frame(path)
    assert list(frame["contract_02"]) == ["sc2501", "sc2502"]
    assert list(frame["price_12"]) == [269, 278]
    assert list(FuturesCalendarResearchAdapter.add_features(frame)["roll_node"]) == [1, 1]


def test_missing_claim_ids_and_unknown_evidence_are_distinct_and_reset_between_calls():
    claims = [{"claim_id": "x", "evidence_ids": []}, {"claim_id": "y", "evidence_ids": ["absent"]}]
    result = audit_candidate_semantic_contract({"prediction_contract": {"claims": claims}})
    assert result["claim_missing_evidence_ids"] == 1
    assert result["claim_missing_evidence_refs"] == 1
    assert result["hard_fail_reasons"] == ["prediction_contract_claim_missing_evidence_ids"]
    empty = audit_candidate_semantic_contract({})
    assert empty["claim_missing_evidence_ids"] == empty["claim_missing_evidence_refs"] == 0
    assert empty["evidence_alignment_status"] == "legacy"


def test_repeated_trace_is_one_ledger_entry_but_keeps_both_sources():
    candidate = {"prediction_trace_id": "report-A"}
    result = build_governance_plane_artifact(candidates=[candidate, dict(candidate)])
    assert result["source_chain"] == ["governance.gate_artifact_v2"]
    ledger = result["prediction_trace_ledger"]
    assert ledger == result["governance_plane_v2"]["prediction_trace_ledger"]
    assert ledger["trace_count"] == 1
    assert ledger["entries"][0]["source_count"] == 2
    assert ledger["entries"][0]["prediction_trace_id"] == "report-A"


@pytest.mark.asyncio
async def test_incomplete_contract_stops_before_reading_market_data():
    attempted = []

    class Prices:
        async def get_klines(self, code, limit):
            attempted.append(code)
            return []

    result = await gate_1_fast_screen({}, Prices())
    assert not attempted
    assert not result.passed
    assert "portfolio_spec_missing" in result.reasons
    assert result.metrics["contract_gate_status"] == "failed"
    assert result.metrics["sharpe_values"] == []

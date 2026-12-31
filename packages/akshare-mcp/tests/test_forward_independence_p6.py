from datetime import date, timedelta

import pytest

from akshare_mcp.services.incubation_factory.forward_verifier import ForwardVerifier


class EvidenceDB:
    def __init__(self, rows):
        self.rows = rows

    async def list_strategy_signal_evidence(self, *, strategy_id, limit):
        return self.rows[:limit]


@pytest.mark.asyncio
async def test_same_day_signal_replication_does_not_increase_independent_n():
    rows = [
        {
            "signal_date": "2026-07-01",
            "code": f"{i % 3:06d}",
            "direction": "long",
            "forward_returns": {"5": 0.02},
        }
        for i in range(60)
    ]
    result = await ForwardVerifier().verify(EvidenceDB(rows), {"id": "s", "strategy_type": "momentum"})
    assert result["sample_rows"] == 60
    assert result["independent_decision_days"] == 1
    assert result["dependency_adjusted_effective_n"] == 1
    assert result["primary_skill_lcb"] == 0.0
    assert result["inference_method"] == "one-vote-per-event-or-decision-day-wilson-lcb-v1"
    assert result["secondary_skill_lcb"] == 0.0


@pytest.mark.asyncio
async def test_event_repetitions_cluster_and_cost_adjusted_return_stays_separate():
    rows = []
    first_day = date(2026, 7, 1)
    for day_index in range(6):
        for repeated in range(10 if day_index == 0 else 1):
            day = (first_day + timedelta(days=day_index * 2)).isoformat()
            rows.append({
                "signal_date": day,
                "code": "000001",
                "direction": "long",
                "event_cluster_id": "single-event" if day_index < 2 else f"event-{day_index}",
                "forward_returns": {"5": 0.01},
            })
    result = await ForwardVerifier().verify(EvidenceDB(rows), {"id": "s", "strategy_type": "momentum"})
    assert result["sample_rows"] == 15
    assert result["independent_decision_days"] == 6
    assert result["event_clusters"] == 5
    assert result["dependency_adjusted_effective_n"] == 5
    assert result["repeated_symbol_direction_rows"] == 9
    assert result["overlapping_holding_period_rows"] == 14
    assert result["mean_directional_return_before_costs"] == 0.01
    assert result["net_return_after_costs"] is None
    assert result["cost_adjustment_status"] == "unknown_cost_inputs"
    assert result["primary_hit_rate"] == 1.0

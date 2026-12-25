"""Synthetic checks for allocation, parameter sequences and signal provenance."""

from __future__ import annotations

import random

import pytest


@pytest.fixture(autouse=True)
def preserve_rng():
    previous = random.getstate()
    try:
        random.seed(123)
        yield
    finally:
        random.setstate(previous)


def test_spawner_parameter_sampling_preserves_rng_order_and_skips_jitter_for_history():
    from strategy_factory.domain.spawner import StrategySpawner

    sampler = StrategySpawner()
    historical = [
        {"strategy_id": str(i), "strategy_type": "ma_cross", "params": {"short_period": 5 + i}, "oos_passed": True}
        for i in range(3)
    ]
    before = random.getstate()
    _, source, sample_count = sampler._resolved_varied_defaults(
        "ma_cross", 0, snapshot={"historical_parameter_samples": historical},
    )
    assert (source, sample_count) == ("historical_distribution", 3)
    assert random.getstate() == before
    assert sampler._legacy_varied_defaults("multi_factor", 0) == {
        "factor_weights": {"value": 0.28, "quality": 0.3, "growth": 0.42}, "lookback": 51,
    }
    assert sampler._legacy_varied_defaults("ma_cross", 1) == {"short_period": 7, "long_period": 34}
    assert random.random() == 0.5362020400339269


def test_spawner_variants_skip_duplicates_without_consuming_the_next_slot(monkeypatch):
    from strategy_factory.domain.spawner import StrategySpawner

    spawner = StrategySpawner()
    seeds = [{"strategy_type": "rsi", "params": {"window": i, "bound": 10}} for i in range(3)]
    slots = []

    def draw(strategy_type, idx, **kwargs):
        slots.append(idx)
        return {"bound": 10, "window": 1 if len(slots) == 1 else 4}, "fixed_defaults", 0

    monkeypatch.setattr(spawner, "_resolved_varied_defaults", draw)
    variants = spawner._expand_signal_variants({"fear_greed_index": 12}, seeds)
    assert slots == [3, 3]
    assert [c["params"] for c in variants] == [{"bound": 10, "window": 4}]
    assert variants[0]["generation_reason"]["source"] == "signal_variation"
    assert spawner._expand_signal_variants(
        {"fear_greed_index": 12, "family_gate_feedback": {"rsi": {"freeze_active": True}}}, seeds
    ) == []
    assert slots == [3, 3]


def test_spawner_quota_fallback_does_not_count_as_effective_signal():
    from strategy_factory.domain.spawner import StrategySpawner

    spawner = StrategySpawner()
    assert spawner._fill_gaps({"event_driven": {"event_count": 1}}) == []
    fallback = spawner._fill_gaps({})
    assert len(fallback) == 1
    assert fallback[0]["strategy_type"] == "quality_factor"
    assert fallback[0]["quota_fill"]["preferred_rank"] == 1
    assert fallback[0]["quota_fill"]["slot_index"] == 1
    summary = spawner._build_spawn_report(fallback)["summary"]
    assert summary["quota_fill_mode_counts"] == {"no_signal_fallback": 1}
    assert summary["quota_fill_quality_counts"] == {"fallback_only": 1}
    assert summary["effective_quota_fill_count"] == 0


def test_spawner_standalone_sampling_and_report_observe_quality_and_source_caps():
    from strategy_factory.domain.spawning.parameters import ParameterSampling
    from strategy_factory.domain.spawning.report import SpawnReporting

    params, source, count = ParameterSampling()._resolved_varied_defaults("ma_cross", 1)
    assert (params, source, count) == ({"short_period": 7, "long_period": 32}, "fixed_defaults", 0)
    summary = SpawnReporting._build_spawn_report(
        [{"strategy_type": "ma_cross", "params": params, "generation_reason": {"source": "fear_greed"}}],
        source_raw_counts={"fear_greed": 4}, source_budget_caps={"fear_greed": 1},
    )["summary"]
    assert summary["source_trimmed_count"] == 3
    assert summary["trend_cluster_ratio"] == 1.0
    assert summary["pool_profile_distribution"] == {"cycle_resource": 1}


def test_spawner_event_anchor_rejects_conflicts_and_keeps_verified_sources_in_order():
    from strategy_factory.domain.spawning.events import EventSignals

    source = EventSignals()
    event = {
        "event_id": "verified-id",
        "verified_event_anchor": True,
        "source": "market_events_normalized",
        "source_doc_uids": ["doc-a", "doc-b", "doc-a"],
        "source_tier": "tier_a",
        "themes": [{"theme_name": "news", "target_symbols": ["600519", "002415"]}],
    }
    conflict = dict(event, event_id="conflict", validation_summary={"conflict_count": 1})
    snapshot = {"event_driven": {"events": [conflict, event]}}
    assert source._snapshot_event_anchor(snapshot)["id"] == "verified-id"
    candidate, = source._from_event_driven(snapshot)
    assert candidate["research_task"]["event_anchor_id"] == "verified-id"
    assert candidate["research_task"]["source_doc_uids"] == ["doc-a", "doc-b"]
    assert candidate["target_symbols"] == ["600519", "002415"]


def test_spawner_factor_pool_preserves_validation_source_across_fields():
    from strategy_factory.domain.spawning.factors import FactorSignals

    factor = {
        "factor_id": "gp-a", "family": "value", "expression_dsl": "rank(roe)", "fitness": 1.2,
        "validation_summary": {
            "artifact_id": "audit-a",
            "evidence_summary": {"sample_dates": 120, "rank_ic_ir": 1.0, "lookahead_risk": "low"},
        },
    }
    candidate, = FactorSignals()._from_factor_pool({"factory_pool_factors": [factor]})
    assert candidate["source_candidate_artifact_id"] == "audit-a"
    assert candidate["factor_pool_metadata"]["source_validation_artifact_id"] == "audit-a"
    assert candidate["params"]["candidate_provenance"] is candidate["candidate_provenance"]
    assert candidate["params"]["validation_profile"] is not candidate["validation_profile"]


def test_spawner_quota_allocation_limits_trend_concentration_and_honors_freezes():
    from strategy_factory.domain.spawning.quotas import QuotaFill

    allocator = QuotaFill()
    seeds = [{"strategy_type": "ma_cross"}]
    fills = allocator._fill_gaps(
        {"family_gate_feedback": {"quality_factor": {"freeze_active": True}}}, seeds,
    )
    assert fills and "quality_factor" not in [item["strategy_type"] for item in fills]
    for index, item in enumerate(fills):
        if item["strategy_type"] in allocator._TREND_CLUSTER_TYPES:
            batch = seeds + fills[: index + 1]
            assert allocator._trend_cluster_count(batch) * 2 <= len(batch)
    assert seeds == [{"strategy_type": "ma_cross"}]
    assert len(fills) <= allocator._quota_fill_budget({}, 1)


def test_spawner_event_source_caps_preserve_order_and_uncapped_factor_pool(monkeypatch):
    from strategy_factory.domain.spawning.budgets import SignalBudgets

    monkeypatch.setattr(SignalBudgets, "_event_ready_source_cap", staticmethod(lambda **kwargs: 1))
    monkeypatch.setattr(
        SignalBudgets, "_event_ready_source_weights",
        staticmethod(lambda **kwargs: {"fear_greed": 0.3, "factor_pool": 0.0}),
    )
    batches = {"fear_greed": [{"id": i} for i in range(4)], "factor_pool": [{"id": 5}, {"id": 6}]}
    selected, raw, caps, weights = SignalBudgets._merge_signal_batches(
        batches, event_ready=True, event_ready_supplemental=False,
    )
    assert [item["id"] for item in selected] == [0, 5, 6]
    assert raw == {"fear_greed": 4, "factor_pool": 2}
    assert caps["fear_greed"] == 1 and caps["factor_pool"] is None
    assert weights["factor_pool"] == 0.0


def test_input_fallback_reports_exception_class_and_runtime_location(caplog):
    from strategy_factory.domain.spawning.candidates import CandidateFields

    class InvalidNumber:
        def __float__(self):
            raise ValueError()

    assert CandidateFields._safe_float(InvalidNumber()) == 0.0
    record = caplog.records[-1]
    assert "ValueError" in record.getMessage()
    assert "packages/" not in record.getMessage()
    assert record.name == "strategy_factory.domain.spawning.candidates"
    assert record.filename == "candidates.py" and record.lineno > 0

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from strategy_factory.application.research.event_impact import (
    EventEvidence,
    EventImpactRegistration,
    EventReturnObservation,
    TradeImpactObservation,
    analyze_event_impact,
)


UTC = timezone.utc


def _registration(*, risk_only: bool = False) -> EventImpactRegistration:
    return EventImpactRegistration(
        event_id="event-1",
        registration_id="reg-1",
        registered_at=datetime(2025, 1, 1, tzinfo=UTC),
        decision_as_of=datetime(2025, 1, 6, 9, tzinfo=UTC),
        evaluation_as_of=datetime(2025, 2, 1, tzinfo=UTC),
        event_zero=datetime(2025, 1, 6, 9, 30, tzinfo=UTC),
        estimation_start=date(2025, 1, 1),
        estimation_end=date(2025, 1, 5),
        event_start=date(2025, 1, 6),
        event_end=date(2025, 1, 7),
        trade_start=date(2025, 1, 6),
        trade_end=date(2025, 1, 7),
        market_benchmark_id="market-cn",
        industry_benchmark_id="industry-bank",
        issuer_id="issuer-1",
        event_cluster_id="issuer-1-2025-01",
        symbols=("000001",),
        theme_ids=("bank",),
        confounder_evidence_ids=("confounder-1",),
        estimation_sessions=tuple(date(2025, 1, day) for day in (1, 2, 3, 4, 5)),
        event_sessions=(date(2025, 1, 6), date(2025, 1, 7)),
        trade_sessions=(date(2025, 1, 6), date(2025, 1, 7)),
        risk_only=risk_only,
        min_estimation_observations=5,
    )


def _returns() -> list[EventReturnObservation]:
    rows = []
    for i in range(5):
        market = (-0.02, -0.01, 0.0, 0.01, 0.03)[i]
        industry = (0.01, -0.015, 0.005, 0.02, -0.005)[i]
        rows.append(
            EventReturnObservation(
                session_date=date(2025, 1, i + 1),
                symbol="000001",
                security_return=0.001 + 0.8 * market + 0.4 * industry,
                market_return=market,
                industry_return=industry,
                available_at=datetime(2025, 1, i + 2, 18, tzinfo=UTC),
                market_benchmark_id="market-cn",
                industry_benchmark_id="industry-bank",
            )
        )
    # The stock merely follows its benchmark relationship during a joint rally.
    for i in range(2):
        market, industry = 0.05, 0.04
        rows.append(
            EventReturnObservation(
                session_date=date(2025, 1, i + 6),
                symbol="000001",
                security_return=0.001 + 0.8 * market + 0.4 * industry,
                market_return=market,
                industry_return=industry,
                available_at=datetime(2025, 1, i + 7, 18, tzinfo=UTC),
                market_benchmark_id="market-cn",
                industry_benchmark_id="industry-bank",
            )
        )
    return rows


def test_event_fact_strength_and_market_reaction_are_separate_from_probability():
    evidence = [
        EventEvidence(
            "doc-a",
            "issuer-site",
            "tier_a",
            True,
            "positive",
            datetime(2025, 1, 5, 16, tzinfo=UTC),
        ),
        EventEvidence(
            "doc-b",
            "issuer-site",
            "tier_a",
            True,
            "positive",
            datetime(2025, 1, 5, 17, tzinfo=UTC),
            "repost",
            "doc-a",
        ),
        EventEvidence(
            "doc-c",
            "exchange",
            "tier_a",
            True,
            "positive",
            datetime(2025, 1, 5, 18, tzinfo=UTC),
        ),
    ]
    report = analyze_event_impact(_registration(), evidence, _returns(), [])

    assert report.occurrence.status == "supported"
    assert report.occurrence.independent_publisher_count == 2
    assert report.market_response.status == "measured"
    assert report.market_response.market_adjusted_cumulative_return is not None
    assert report.market_response.industry_adjusted_cumulative_return is not None
    assert abs(report.market_response.factor_adjusted_cumulative_return or 0.0) < 1e-8
    assert "benchmark" in report.market_response.interpretation
    assert report.occurrence.direction_probability is None
    assert report.buy_recommendation == "not_evaluated"
    assert report.registration_id == "reg-1"
    assert report.event_cluster_id == "issuer-1-2025-01"


def test_same_publisher_reposts_do_not_create_independent_confirmation():
    evidence = [
        EventEvidence(
            "doc-a",
            "issuer-site",
            "tier_a",
            True,
            "positive",
            datetime(2025, 1, 5, 16, tzinfo=UTC),
        ),
        EventEvidence(
            "repost",
            "issuer-site",
            "tier_b",
            True,
            "positive",
            datetime(2025, 1, 5, 17, tzinfo=UTC),
            "repost",
            "doc-a",
        ),
    ]
    report = analyze_event_impact(_registration(), evidence, _returns(), [])

    assert report.occurrence.independent_publisher_count == 1
    assert report.occurrence.status == "supported_single_publisher"


def test_same_publisher_correction_is_linked_and_supersedes_original_direction():
    report = analyze_event_impact(
        _registration(),
        [
            EventEvidence(
                "original",
                "exchange",
                "tier_a",
                True,
                "positive",
                datetime(2025, 1, 5, 16, tzinfo=UTC),
            ),
            EventEvidence(
                "correction",
                "exchange",
                "tier_a",
                True,
                "negative",
                datetime(2025, 1, 5, 17, tzinfo=UTC),
                "correction",
                "original",
            ),
        ],
        _returns(),
        [],
    )

    assert report.occurrence.correction_links == (("correction", "original"),)
    assert report.occurrence.superseded_evidence_ids == ("original",)
    assert report.occurrence.direction_labels == ("negative",)
    assert report.occurrence.independent_publisher_count == 1


def test_cross_publisher_repost_is_invalid_relation_not_independent_support():
    report = analyze_event_impact(
        _registration(),
        [
            EventEvidence(
                "original",
                "publisher-a",
                "tier_a",
                True,
                "positive",
                datetime(2025, 1, 5, 16, tzinfo=UTC),
            ),
            EventEvidence(
                "repost",
                "publisher-b",
                "tier_a",
                True,
                "positive",
                datetime(2025, 1, 5, 17, tzinfo=UTC),
                "repost",
                "original",
            ),
        ],
        _returns(),
        [],
    )

    assert report.occurrence.status == "invalid_data"
    assert report.occurrence.reasons == ("invalid_source_relation",)


def test_conflicting_source_direction_is_visible_and_not_silently_resolved():
    evidence = [
        EventEvidence(
            "doc-a",
            "exchange",
            "tier_a",
            True,
            "positive",
            datetime(2025, 1, 5, 16, tzinfo=UTC),
        ),
        EventEvidence(
            "doc-b",
            "issuer",
            "tier_a",
            True,
            "negative",
            datetime(2025, 1, 5, 17, tzinfo=UTC),
        ),
    ]
    report = analyze_event_impact(_registration(), evidence, _returns(), [])

    assert report.occurrence.status == "conflicted"
    assert report.occurrence.conflict_publisher_ids == ("exchange", "issuer")
    assert report.occurrence.direction_probability is None


def test_risk_only_valid_event_never_creates_buy_recommendation():
    report = analyze_event_impact(
        _registration(risk_only=True),
        [
            EventEvidence(
                "doc-a",
                "exchange",
                "tier_a",
                True,
                "negative",
                datetime(2025, 1, 5, 17, tzinfo=UTC),
            )
        ],
        _returns(),
        [
            TradeImpactObservation(date(2025, 1, 6), 0.02, 10, 5, 0.01, 5, 3),
            TradeImpactObservation(date(2025, 1, 7), 0.01, 10, 5, 0.01, 5, 3),
        ],
    )

    assert report.occurrence.status == "supported_single_publisher"
    assert report.trading_increment.status == "measured"
    assert report.buy_recommendation == "prohibited_risk_only_event"
    assert report.trading_increment.net_increment == pytest.approx(0.00908075)


def test_missing_event_window_observations_are_not_zero_filled():
    rows = [r for r in _returns() if r.session_date != date(2025, 1, 7)]
    report = analyze_event_impact(_registration(), [], rows, [])

    assert report.market_response.status == "insufficient_data"
    assert report.market_response.missing_sessions == (date(2025, 1, 7),)
    assert report.market_response.missing_observation_keys == (
        (date(2025, 1, 7), "000001"),
    )
    assert report.market_response.market_adjusted_cumulative_return is None


def test_duplicate_or_misaligned_market_observations_block_market_response():
    rows = _returns()
    rows.append(rows[-1])
    report = analyze_event_impact(_registration(), [], rows, [])

    assert report.market_response.status == "invalid_data"
    assert "duplicate_session_symbol" in report.market_response.reasons


def test_lookahead_data_is_rejected_for_decision_inputs():
    rows = _returns()
    rows[0] = EventReturnObservation(
        session_date=rows[0].session_date,
        symbol=rows[0].symbol,
        security_return=rows[0].security_return,
        market_return=rows[0].market_return,
        industry_return=rows[0].industry_return,
        available_at=datetime(2025, 2, 2, tzinfo=UTC),
        market_benchmark_id="market-cn",
        industry_benchmark_id="industry-bank",
    )
    with pytest.raises(ValueError, match="evaluation_as_of"):
        analyze_event_impact(_registration(), [], rows, [])


def test_late_event_evidence_is_preserved_but_excluded_from_original_decision():
    report = analyze_event_impact(
        _registration(),
        [
            EventEvidence(
                "late-1",
                "exchange",
                "tier_a",
                True,
                "positive",
                datetime(2025, 1, 6, 9, 5, tzinfo=UTC),
            )
        ],
        _returns(),
        [],
    )

    assert report.occurrence.status == "insufficient_as_of_evidence"
    assert report.occurrence.excluded_evidence_ids == ("late-1",)
    assert report.occurrence.independent_publisher_count == 0


def test_required_source_quota_is_not_filled_by_same_publisher_reposts():
    registration = EventImpactRegistration(
        **{**_registration().__dict__, "required_publisher_quota": 2}
    )
    report = analyze_event_impact(
        registration,
        [
            EventEvidence(
                "doc-a",
                "publisher-a",
                "tier_a",
                True,
                "positive",
                datetime(2025, 1, 5, 16, tzinfo=UTC),
            ),
            EventEvidence(
                "doc-b",
                "publisher-a",
                "tier_a",
                True,
                "positive",
                datetime(2025, 1, 5, 17, tzinfo=UTC),
                "repost",
                "doc-a",
            ),
        ],
        _returns(),
        [],
    )

    assert report.occurrence.status == "source_quota_exhausted"
    assert report.occurrence.independent_publisher_count == 1
    assert report.occurrence.source_quota_met is False


def test_empty_symbol_scope_intersection_is_reported_explicitly():
    report = analyze_event_impact(_registration(), [], [], [])

    assert report.market_response.status == "insufficient_data"
    assert report.market_response.scope_intersection_symbols == ()
    assert "scope_intersection_empty" in report.market_response.reasons


def test_multi_symbol_scope_averages_each_symbol_event_car_separately():
    original = _registration()
    registration = EventImpactRegistration(
        **{**original.__dict__, "symbols": ("000001", "000002")}
    )
    rows = _returns()
    rows.extend(
        EventReturnObservation(
            session_date=row.session_date,
            symbol="000002",
            security_return=row.security_return
            + (0.01 if row.session_date in registration.event_sessions else 0.0),
            market_return=row.market_return,
            industry_return=row.industry_return,
            available_at=row.available_at,
            market_benchmark_id=row.market_benchmark_id,
            industry_benchmark_id=row.industry_benchmark_id,
        )
        for row in _returns()
    )
    report = analyze_event_impact(registration, [], rows, [])

    assert report.market_response.status == "measured"
    assert report.market_response.scope_intersection_symbols == ("000001", "000002")
    assert report.market_response.factor_adjusted_cumulative_return == pytest.approx(
        0.01
    )


def test_trade_increment_requires_complete_matched_post_cost_and_risk_rows():
    report = analyze_event_impact(
        _registration(),
        [],
        _returns(),
        [
            TradeImpactObservation(date(2025, 1, 6), 0.02, 10, 5, 0.01, 5, 3),
            TradeImpactObservation(date(2025, 1, 7), 0.01, 10, 5, 0.01, 5, 3),
        ],
    )

    assert report.trading_increment.status == "measured"
    assert report.trading_increment.strategy_net_return == pytest.approx(
        (1.019 * 1.009) - 1
    )
    assert report.trading_increment.baseline_net_return == pytest.approx(
        (1.0095 * 1.0095) - 1
    )
    assert report.trading_increment.net_increment == pytest.approx(0.00908075)
    assert report.trading_increment.observation_count == 2


def test_negative_cost_or_risk_is_rejected_instead_of_becoming_a_benefit():
    report = analyze_event_impact(
        _registration(),
        [],
        _returns(),
        [
            TradeImpactObservation(date(2025, 1, 6), 0.02, -5, 5, 0.01, 5, 3),
            TradeImpactObservation(date(2025, 1, 7), 0.01, 5, 5, 0.01, 5, 3),
        ],
    )

    assert report.trading_increment.status == "invalid_data"
    assert report.trading_increment.net_increment is None


def test_registration_rejects_unordered_windows_and_ambiguous_benchmarks():
    with pytest.raises(ValueError, match="estimation window"):
        EventImpactRegistration(
            **{**_registration().__dict__, "estimation_end": date(2025, 1, 6)}
        )
    with pytest.raises(ValueError, match="distinct"):
        EventImpactRegistration(
            **{**_registration().__dict__, "industry_benchmark_id": "market-cn"}
        )


def test_event_zero_is_interpreted_in_registered_exchange_timezone():
    registration = EventImpactRegistration(
        **{
            **_registration().__dict__,
            "exchange_timezone": "Asia/Shanghai",
            "event_zero": datetime(2025, 1, 5, 16, 30, tzinfo=UTC),
        }
    )
    assert registration.exchange_timezone == "Asia/Shanghai"


def test_unknown_exchange_timezone_is_rejected():
    with pytest.raises(ValueError, match="IANA timezone"):
        EventImpactRegistration(
            **{**_registration().__dict__, "exchange_timezone": "Mars/Olympus"}
        )

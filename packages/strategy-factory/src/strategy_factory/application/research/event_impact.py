"""Registered, evidence-linked market-event impact analysis.

The report deliberately keeps event occurrence, market response, and trading
increment as separate measurements. Its source-strength score is a bounded
evidence descriptor and is never a probability of price direction.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class EventImpactRegistration:
    """Analysis choices frozen before evaluation results are inspected."""

    event_id: str
    registration_id: str
    registered_at: datetime
    decision_as_of: datetime
    evaluation_as_of: datetime
    event_zero: datetime
    estimation_start: date
    estimation_end: date
    event_start: date
    event_end: date
    trade_start: date
    trade_end: date
    market_benchmark_id: str
    industry_benchmark_id: str
    issuer_id: str
    event_cluster_id: str
    symbols: tuple[str, ...]
    theme_ids: tuple[str, ...]
    confounder_evidence_ids: tuple[str, ...]
    estimation_sessions: tuple[date, ...]
    event_sessions: tuple[date, ...]
    trade_sessions: tuple[date, ...]
    required_publisher_quota: int = 1
    exchange_timezone: str = "UTC"
    risk_only: bool = False
    min_estimation_observations: int = 5

    def __post_init__(self) -> None:
        if not self.event_id.strip() or not self.registration_id.strip():
            raise ValueError("event and registration identities are required")
        for value, name in (
            (self.registered_at, "registered_at"),
            (self.decision_as_of, "decision_as_of"),
            (self.evaluation_as_of, "evaluation_as_of"),
            (self.event_zero, "event_zero"),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
        if not self.registered_at <= self.decision_as_of <= self.evaluation_as_of:
            raise ValueError(
                "registration, decision, and evaluation times are unordered"
            )
        if self.registered_at > self.event_zero:
            raise ValueError("event impact registration must precede event_zero")
        if (
            not self.estimation_start
            <= self.estimation_end
            < self.event_start
            <= self.event_end
        ):
            raise ValueError("estimation window must end before the event window")
        try:
            exchange_zone = ZoneInfo(self.exchange_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(
                "exchange_timezone must be an installed IANA timezone"
            ) from exc
        event_zero_local_date = self.event_zero.astimezone(exchange_zone).date()
        if not self.event_start <= event_zero_local_date <= self.event_end:
            raise ValueError("event_zero must fall inside the registered event window")
        if self.trade_start > self.trade_end:
            raise ValueError("trade window is unordered")
        for label, sessions, start, end in (
            (
                "estimation",
                self.estimation_sessions,
                self.estimation_start,
                self.estimation_end,
            ),
            ("event", self.event_sessions, self.event_start, self.event_end),
            ("trade", self.trade_sessions, self.trade_start, self.trade_end),
        ):
            if not sessions or tuple(sorted(set(sessions))) != sessions:
                raise ValueError(
                    f"{label} sessions must be non-empty, sorted, and unique"
                )
            if any(day < start or day > end for day in sessions):
                raise ValueError(
                    f"{label} sessions must be inside the registered window"
                )
        if event_zero_local_date not in self.event_sessions:
            raise ValueError("event_zero must be one of the registered event sessions")
        if max(self.estimation_sessions) >= min(self.event_sessions):
            raise ValueError("estimation sessions must precede event sessions")
        if (
            not self.market_benchmark_id.strip()
            or not self.industry_benchmark_id.strip()
        ):
            raise ValueError("market and industry benchmark identities are required")
        if self.market_benchmark_id == self.industry_benchmark_id:
            raise ValueError(
                "market and industry benchmark identities must be distinct"
            )
        if not self.issuer_id.strip() or not self.event_cluster_id.strip():
            raise ValueError(
                "issuer and same-company event cluster identities are required"
            )
        if not self.symbols or len(set(self.symbols)) != len(self.symbols):
            raise ValueError("symbols must be non-empty and unique")
        if self.min_estimation_observations < 3:
            raise ValueError("min_estimation_observations must be at least three")
        if self.required_publisher_quota < 1:
            raise ValueError("required_publisher_quota must be positive")


@dataclass(frozen=True)
class EventEvidence:
    """One source record supporting or contradicting the event facts."""

    evidence_id: str
    publisher_id: str
    tier: str
    verified: bool
    direction: str
    available_at: datetime | None = None
    relation_kind: str = "original"
    related_evidence_id: str | None = None

    def __post_init__(self) -> None:
        if self.available_at is not None and (
            self.available_at.tzinfo is None or self.available_at.utcoffset() is None
        ):
            raise ValueError("event evidence available_at must be timezone-aware")
        if self.relation_kind not in {"original", "repost", "correction"}:
            raise ValueError("relation_kind must be original, repost, or correction")
        if self.relation_kind == "correction" and not self.related_evidence_id:
            raise ValueError("a correction must reference the evidence it corrects")


@dataclass(frozen=True)
class EventReturnObservation:
    """Aligned simple returns for one symbol and session."""

    session_date: date
    symbol: str
    security_return: float
    market_return: float
    industry_return: float
    available_at: datetime
    market_benchmark_id: str
    industry_benchmark_id: str

    def __post_init__(self) -> None:
        if self.available_at.tzinfo is None or self.available_at.utcoffset() is None:
            raise ValueError("return available_at must be timezone-aware")


@dataclass(frozen=True)
class TradeImpactObservation:
    """Matched strategy and baseline results for one registered session.

    Returns are decimal fractions. Cost and risk fields are basis points for
    the session, using the same declared notional and risk convention.
    """

    session_date: date
    strategy_gross_return: float | None
    strategy_cost_bps: float | None
    strategy_risk_bps: float | None
    baseline_gross_return: float | None
    baseline_cost_bps: float | None
    baseline_risk_bps: float | None


@dataclass(frozen=True)
class OccurrenceAssessment:
    status: str
    verified_evidence_ids: tuple[str, ...]
    independent_publisher_ids: tuple[str, ...]
    independent_publisher_count: int
    source_strength_score: float | None
    direction_labels: tuple[str, ...]
    conflict_publisher_ids: tuple[str, ...]
    correction_links: tuple[tuple[str, str], ...]
    superseded_evidence_ids: tuple[str, ...]
    excluded_evidence_ids: tuple[str, ...]
    required_publisher_quota: int
    source_quota_met: bool
    reasons: tuple[str, ...]
    direction_probability: None = None


@dataclass(frozen=True)
class MarketResponseAssessment:
    status: str
    estimation_observation_count: int
    event_observation_count: int
    market_beta: float | None
    industry_beta: float | None
    intercept: float | None
    market_adjusted_cumulative_return: float | None
    industry_adjusted_cumulative_return: float | None
    factor_adjusted_cumulative_return: float | None
    missing_sessions: tuple[date, ...]
    missing_observation_keys: tuple[tuple[date, str], ...]
    scope_intersection_symbols: tuple[str, ...]
    reasons: tuple[str, ...]
    interpretation: str


@dataclass(frozen=True)
class TradingIncrementAssessment:
    status: str
    observation_count: int
    missing_sessions: tuple[date, ...]
    strategy_net_return: float | None
    baseline_net_return: float | None
    net_increment: float | None
    strategy_risk_bps: float | None
    baseline_risk_bps: float | None
    risk_increment_bps: float | None
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class EventImpactReport:
    event_id: str
    registration_id: str
    event_cluster_id: str
    issuer_id: str
    symbol_ids: tuple[str, ...]
    theme_ids: tuple[str, ...]
    event_zero: datetime
    estimation_window: tuple[date, date]
    event_window: tuple[date, date]
    trade_window: tuple[date, date]
    market_benchmark_id: str
    industry_benchmark_id: str
    confounder_evidence_ids: tuple[str, ...]
    occurrence: OccurrenceAssessment
    market_response: MarketResponseAssessment
    trading_increment: TradingIncrementAssessment
    buy_recommendation: str

    def to_mapping(self) -> dict[str, Any]:
        """Return a JSON-friendly mapping while preserving missing values."""

        def convert(value: Any) -> Any:
            if isinstance(value, (date, datetime)):
                return value.isoformat()
            if isinstance(value, tuple):
                return [convert(item) for item in value]
            if isinstance(value, dict):
                return {key: convert(item) for key, item in value.items()}
            return value

        return convert(asdict(self))


def analyze_event_impact(
    registration: EventImpactRegistration,
    evidence: Iterable[EventEvidence],
    returns: Iterable[EventReturnObservation],
    trading: Iterable[TradeImpactObservation],
) -> EventImpactReport:
    """Build separate occurrence, market-response, and trading assessments.

    Rows made available after evaluation_as_of are rejected. Missing event
    rows are reported as missing and never filled with zero. This function
    does not infer a price-direction probability or issue an execution order.
    """

    evidence_rows = tuple(evidence)
    return_rows = tuple(returns)
    trade_rows = tuple(trading)
    if any(
        row.available_at is not None
        and row.available_at > registration.evaluation_as_of
        for row in evidence_rows
    ):
        raise ValueError("evidence availability is after evaluation_as_of")
    if any(row.available_at > registration.evaluation_as_of for row in return_rows):
        raise ValueError("return availability is after evaluation_as_of")

    occurrence = _assess_occurrence(
        evidence_rows,
        decision_as_of=registration.decision_as_of,
        required_publisher_quota=registration.required_publisher_quota,
    )
    market = _assess_market_response(registration, return_rows)
    increment = _assess_trading_increment(registration, trade_rows)
    recommendation = (
        "prohibited_risk_only_event" if registration.risk_only else "not_evaluated"
    )
    return EventImpactReport(
        event_id=registration.event_id,
        registration_id=registration.registration_id,
        event_cluster_id=registration.event_cluster_id,
        issuer_id=registration.issuer_id,
        symbol_ids=registration.symbols,
        theme_ids=registration.theme_ids,
        event_zero=registration.event_zero,
        estimation_window=(registration.estimation_start, registration.estimation_end),
        event_window=(registration.event_start, registration.event_end),
        trade_window=(registration.trade_start, registration.trade_end),
        market_benchmark_id=registration.market_benchmark_id,
        industry_benchmark_id=registration.industry_benchmark_id,
        confounder_evidence_ids=registration.confounder_evidence_ids,
        occurrence=occurrence,
        market_response=market,
        trading_increment=increment,
        buy_recommendation=recommendation,
    )


def _assess_occurrence(
    evidence: tuple[EventEvidence, ...],
    *,
    decision_as_of: datetime,
    required_publisher_quota: int,
) -> OccurrenceAssessment:
    ids = [row.evidence_id.strip() for row in evidence]
    if any(not value for value in ids):
        raise ValueError("event evidence ids must be non-empty")
    if len(ids) != len(set(ids)):
        return OccurrenceAssessment(
            "invalid_data",
            (),
            (),
            0,
            None,
            (),
            (),
            (),
            (),
            tuple(ids),
            required_publisher_quota,
            False,
            ("duplicate_or_empty_evidence_id",),
            None,
        )
    eligible = tuple(
        row
        for row in evidence
        if row.available_at is not None and row.available_at <= decision_as_of
    )
    excluded = tuple(sorted(row.evidence_id for row in evidence if row not in eligible))
    eligible_ids = {row.evidence_id for row in eligible}
    invalid_relations = [
        row.evidence_id
        for row in eligible
        if row.relation_kind in {"repost", "correction"}
        and row.related_evidence_id not in eligible_ids
    ]
    invalid_relations.extend(
        row.evidence_id
        for row in eligible
        if row.relation_kind in {"repost", "correction"}
        and next(
            (
                parent
                for parent in eligible
                if parent.evidence_id == row.related_evidence_id
            ),
            None,
        )
        is not None
        and next(
            parent
            for parent in eligible
            if parent.evidence_id == row.related_evidence_id
        ).publisher_id
        != row.publisher_id
    )
    correction_links = tuple(
        sorted(
            (row.evidence_id, str(row.related_evidence_id))
            for row in eligible
            if row.relation_kind == "correction"
        )
    )
    superseded = tuple(sorted(parent_id for _child_id, parent_id in correction_links))
    if invalid_relations:
        return OccurrenceAssessment(
            "invalid_data",
            (),
            (),
            0,
            None,
            (),
            (),
            correction_links,
            superseded,
            excluded,
            required_publisher_quota,
            False,
            ("invalid_source_relation",),
            None,
        )
    verified = tuple(row for row in eligible if row.verified)
    superseded_verified_ids = {
        row.evidence_id for row in verified if row.evidence_id in superseded
    }
    active_verified = tuple(
        row for row in verified if row.evidence_id not in superseded_verified_ids
    )
    publishers = tuple(
        sorted(
            {
                row.publisher_id.strip()
                for row in active_verified
                if row.publisher_id.strip()
            }
        )
    )
    directions = tuple(
        sorted(
            {
                row.direction.strip().lower()
                for row in active_verified
                if row.direction.strip().lower() in {"positive", "negative"}
            }
        )
    )
    conflicts = ()
    if len(directions) > 1:
        conflicts = tuple(
            sorted(
                {
                    row.publisher_id.strip()
                    for row in active_verified
                    if row.direction.strip().lower() in directions
                }
            )
        )
        status = "conflicted"
    elif not verified:
        status = "insufficient_as_of_evidence" if evidence else "no_evidence"
    elif len(publishers) < required_publisher_quota:
        status = "source_quota_exhausted"
    elif len(publishers) >= 2:
        status = "supported"
    else:
        status = "supported_single_publisher"
    tier_weight = {"tier_a": 1.0, "tier_b": 0.7, "tier_c": 0.4}
    weight_by_publisher: dict[str, float] = {}
    for row in active_verified:
        publisher = row.publisher_id.strip()
        if publisher:
            weight_by_publisher[publisher] = max(
                weight_by_publisher.get(publisher, 0.0),
                tier_weight.get(row.tier.lower(), 0.2),
            )
    score = (
        min(1.0, sum(weight_by_publisher.values()) / 2.0)
        if weight_by_publisher
        else None
    )
    reasons = []
    if status == "source_quota_exhausted":
        reasons.append("required_independent_publisher_quota_not_met")
    if any(row.verified and not row.publisher_id.strip() for row in eligible):
        reasons.append("verified_evidence_missing_publisher")
    if len(directions) > 1:
        reasons.append("verified_sources_disagree_on_direction")
    if excluded:
        reasons.append("evidence_unavailable_at_decision_cutoff")
    return OccurrenceAssessment(
        status=status,
        verified_evidence_ids=tuple(sorted(row.evidence_id for row in verified)),
        independent_publisher_ids=publishers,
        independent_publisher_count=len(publishers),
        source_strength_score=score,
        direction_labels=directions,
        conflict_publisher_ids=conflicts,
        correction_links=correction_links,
        superseded_evidence_ids=superseded,
        excluded_evidence_ids=excluded,
        required_publisher_quota=required_publisher_quota,
        source_quota_met=len(publishers) >= required_publisher_quota,
        reasons=tuple(reasons),
        direction_probability=None,
    )


def _assess_market_response(
    registration: EventImpactRegistration,
    rows: tuple[EventReturnObservation, ...],
) -> MarketResponseAssessment:
    invalid: list[str] = []
    seen: set[tuple[date, str]] = set()
    matched_symbols = tuple(
        sorted({row.symbol for row in rows if row.symbol in registration.symbols})
    )
    for row in rows:
        if (
            row.session_date not in registration.estimation_sessions
            and row.session_date not in registration.event_sessions
        ):
            invalid.append("session_outside_registered_windows")
        key = (row.session_date, row.symbol)
        if key in seen:
            invalid.append("duplicate_session_symbol")
        seen.add(key)
        if row.symbol not in registration.symbols:
            invalid.append("unregistered_symbol")
        if row.market_benchmark_id != registration.market_benchmark_id:
            invalid.append("market_benchmark_identity_mismatch")
        if row.industry_benchmark_id != registration.industry_benchmark_id:
            invalid.append("industry_benchmark_identity_mismatch")
        if any(
            not math.isfinite(value) or value <= -1.0
            for value in (row.security_return, row.market_return, row.industry_return)
        ):
            invalid.append("invalid_return_value")
    if invalid:
        return _empty_market(
            "invalid_data", len(rows), tuple(sorted(set(invalid))), matched_symbols
        )

    estimation = [
        row
        for row in rows
        if registration.estimation_start
        <= row.session_date
        <= registration.estimation_end
    ]
    event = [
        row
        for row in rows
        if registration.event_start <= row.session_date <= registration.event_end
    ]
    expected_estimation = registration.estimation_sessions
    expected_event_dates = registration.event_sessions
    expected_event_keys = {
        (day, symbol) for day in expected_event_dates for symbol in registration.symbols
    }
    observed_event_keys = {(row.session_date, row.symbol) for row in event}
    expected_estimation_keys = {
        (day, symbol) for day in expected_estimation for symbol in registration.symbols
    }
    observed_estimation_keys = {(row.session_date, row.symbol) for row in estimation}
    missing_estimation = {
        day for day, _symbol in expected_estimation_keys - observed_estimation_keys
    }
    missing_keys = tuple(
        sorted(
            (expected_event_keys - observed_event_keys)
            | (expected_estimation_keys - observed_estimation_keys)
        )
    )
    missing = tuple(sorted({day for day, _symbol in missing_keys}))
    if not matched_symbols:
        return MarketResponseAssessment(
            "insufficient_data",
            len(estimation),
            len(event),
            None,
            None,
            None,
            None,
            None,
            None,
            missing,
            missing_keys,
            (),
            ("scope_intersection_empty",),
            "market response was not calculated because the registered symbol scope has no observation intersection",
        )
    required_estimation = registration.min_estimation_observations * len(
        registration.symbols
    )
    if len(estimation) < required_estimation or missing_estimation:
        return MarketResponseAssessment(
            "insufficient_data",
            len(estimation),
            len(event),
            None,
            None,
            None,
            None,
            None,
            None,
            missing,
            missing_keys,
            matched_symbols,
            ("insufficient_estimation_observations",),
            "market response was not estimated because the registered estimation sample is incomplete",
        )
    if missing:
        return MarketResponseAssessment(
            "insufficient_data",
            len(estimation),
            len(event),
            None,
            None,
            None,
            None,
            None,
            None,
            missing,
            missing_keys,
            matched_symbols,
            ("missing_event_window_observations",),
            "market response was not calculated because event-window observations are missing",
        )
    fits = {
        symbol: _fit_two_factor([row for row in estimation if row.symbol == symbol])
        for symbol in registration.symbols
    }
    if any(fit is None for fit in fits.values()):
        return MarketResponseAssessment(
            "insufficient_data",
            len(estimation),
            len(event),
            None,
            None,
            None,
            None,
            None,
            None,
            (),
            (),
            matched_symbols,
            ("singular_estimation_design",),
            "market response was not calculated because benchmark effects are not separately identifiable",
        )
    valid_fits = {symbol: fit for symbol, fit in fits.items() if fit is not None}
    intercept = sum(fit[0] for fit in valid_fits.values()) / len(valid_fits)
    market_beta = sum(fit[1] for fit in valid_fits.values()) / len(valid_fits)
    industry_beta = sum(fit[2] for fit in valid_fits.values()) / len(valid_fits)
    market_by_symbol = [
        sum(
            row.security_return - valid_fits[symbol][1] * row.market_return
            for row in event
            if row.symbol == symbol
        )
        for symbol in registration.symbols
    ]
    industry_by_symbol = [
        sum(
            row.security_return - valid_fits[symbol][2] * row.industry_return
            for row in event
            if row.symbol == symbol
        )
        for symbol in registration.symbols
    ]
    factor_by_symbol = [
        sum(
            row.security_return
            - (
                valid_fits[symbol][0]
                + valid_fits[symbol][1] * row.market_return
                + valid_fits[symbol][2] * row.industry_return
            )
            for row in event
            if row.symbol == symbol
        )
        for symbol in registration.symbols
    ]
    market_car = sum(market_by_symbol) / len(market_by_symbol)
    industry_car = sum(industry_by_symbol) / len(industry_by_symbol)
    factor_car = sum(factor_by_symbol) / len(factor_by_symbol)
    if abs(factor_car) < 1e-10:
        factor_car = 0.0
    if factor_car == 0.0 and all(
        row.market_return > 0 and row.industry_return > 0 for row in event
    ):
        interpretation = "observed security movement is explained by the registered market and industry benchmarks"
    elif factor_car > 0:
        interpretation = "positive factor-adjusted event-window response relative to registered benchmarks"
    elif factor_car < 0:
        interpretation = "negative factor-adjusted event-window response relative to registered benchmarks"
    else:
        interpretation = "no material factor-adjusted event-window response relative to registered benchmarks"
    return MarketResponseAssessment(
        "measured",
        len(estimation),
        len(event),
        market_beta,
        industry_beta,
        intercept,
        market_car,
        industry_car,
        factor_car,
        (),
        (),
        matched_symbols,
        (),
        interpretation,
    )


def _fit_two_factor(
    rows: list[EventReturnObservation],
) -> tuple[float, float, float] | None:
    """Ordinary least squares for intercept + market + industry returns."""
    matrix = [[1.0, row.market_return, row.industry_return] for row in rows]
    target = [row.security_return for row in rows]
    normal = [[sum(x[i] * x[j] for x in matrix) for j in range(3)] for i in range(3)]
    rhs = [sum(x[i] * y for x, y in zip(matrix, target, strict=True)) for i in range(3)]
    augmented = [normal[i] + [rhs[i]] for i in range(3)]
    for column in range(3):
        pivot = max(range(column, 3), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row in range(3):
            if row == column:
                continue
            factor = augmented[row][column]
            augmented[row] = [
                value - factor * pivot_value
                for value, pivot_value in zip(
                    augmented[row], augmented[column], strict=True
                )
            ]
    return augmented[0][3], augmented[1][3], augmented[2][3]


def _assess_trading_increment(
    registration: EventImpactRegistration,
    rows: tuple[TradeImpactObservation, ...],
) -> TradingIncrementAssessment:
    by_date: dict[date, TradeImpactObservation] = {}
    for row in rows:
        if row.session_date not in registration.trade_sessions:
            return TradingIncrementAssessment(
                "invalid_data",
                len(rows),
                (),
                None,
                None,
                None,
                None,
                None,
                None,
                ("trade_session_outside_registration",),
            )
        if row.session_date in by_date:
            return TradingIncrementAssessment(
                "invalid_data",
                len(rows),
                (),
                None,
                None,
                None,
                None,
                None,
                None,
                ("duplicate_trade_session",),
            )
        by_date[row.session_date] = row
    expected = registration.trade_sessions
    missing = tuple(day for day in expected if day not in by_date)
    if not rows:
        return TradingIncrementAssessment(
            "no_observations",
            0,
            expected,
            None,
            None,
            None,
            None,
            None,
            None,
            ("no_trade_observations",),
        )
    required = (
        "strategy_gross_return",
        "strategy_cost_bps",
        "strategy_risk_bps",
        "baseline_gross_return",
        "baseline_cost_bps",
        "baseline_risk_bps",
    )
    if missing or any(
        getattr(row, field) is None for row in rows for field in required
    ):
        reason = (
            "missing_trade_sessions"
            if missing
            else "incomplete_post_cost_or_risk_inputs"
        )
        return TradingIncrementAssessment(
            "insufficient_data",
            len(rows),
            missing,
            None,
            None,
            None,
            None,
            None,
            None,
            (reason,),
        )
    if any(
        not math.isfinite(float(getattr(row, field)))
        for row in rows
        for field in required
    ):
        return TradingIncrementAssessment(
            "invalid_data",
            len(rows),
            (),
            None,
            None,
            None,
            None,
            None,
            None,
            ("invalid_trade_value",),
        )
    if any(
        float(row.strategy_cost_bps) < 0
        or float(row.baseline_cost_bps) < 0
        or float(row.strategy_risk_bps) < 0
        or float(row.baseline_risk_bps) < 0
        for row in rows
    ):
        return TradingIncrementAssessment(
            "invalid_data",
            len(rows),
            (),
            None,
            None,
            None,
            None,
            None,
            None,
            ("negative_cost_or_risk",),
        )
    strategy_net = _compound(
        float(row.strategy_gross_return) - float(row.strategy_cost_bps) / 10_000.0
        for row in rows
    )
    baseline_net = _compound(
        float(row.baseline_gross_return) - float(row.baseline_cost_bps) / 10_000.0
        for row in rows
    )
    strategy_risk = sum(float(row.strategy_risk_bps) for row in rows)
    baseline_risk = sum(float(row.baseline_risk_bps) for row in rows)
    return TradingIncrementAssessment(
        "measured",
        len(rows),
        (),
        strategy_net,
        baseline_net,
        strategy_net - baseline_net,
        strategy_risk,
        baseline_risk,
        strategy_risk - baseline_risk,
        (),
    )


def _compound(values: Iterable[float]) -> float:
    factor = 1.0
    for value in values:
        if value <= -1.0:
            raise ValueError("net daily return must be greater than -100 percent")
        factor *= 1.0 + value
    return factor - 1.0


def _date_range(start: date, end: date) -> Iterable[date]:
    current = start
    while current <= end:
        yield current
        current = date.fromordinal(current.toordinal() + 1)


def _empty_market(
    status: str,
    count: int,
    reasons: tuple[str, ...],
    matched_symbols: tuple[str, ...],
) -> MarketResponseAssessment:
    return MarketResponseAssessment(
        status,
        0,
        count,
        None,
        None,
        None,
        None,
        None,
        None,
        (),
        (),
        matched_symbols,
        reasons,
        "market response was not calculated because input data failed validation",
    )

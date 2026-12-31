from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from strategy_factory.contracts.candidate_contract import (
    build_execution_contract_hash,
    build_tested_object_hash,
)
from strategy_factory.application.tradeability_gate import (
    TRADEABILITY_GATE_VERSION,
    build_tradeability_certificate,
    validate_tradeability_certificate_freshness,
    validate_tradeability_profile,
)


def _profile() -> dict:
    return {
        "profile_version": "strategy_factory.a_share_daily_tradeability.v1",
        "market": "A_share",
        "bar_frequency": "daily",
        "signal_timing": "after_close",
        "execution": {
            "timing": "next_tradable_session",
            "price_policy": "next_session_open",
            "order_policy": "limit_order_with_explicit_cancel_rule",
            "missing_bar_policy": "reject_and_record",
            "partial_fill_policy": "carry_remainder_to_next_tradable_session",
        },
        "universe": {
            "symbols": ["600000"],
            "membership_policy": "point_in_time_index_membership",
            "point_in_time_source": "fixture://universe-v1",
            "delisted_security_coverage": "retain_delisted_constituents",
        },
        "holding_exit": {
            "holding_rule": {"max_sessions": 10},
            "entry_rule": "signal_confirmed_after_close",
            "exit_rule": "fixed_exit_and_risk_stop",
            "corporate_action_policy": "adjust_prices_and_quantities_from_source_events",
        },
        "position_sizing": {"method": "fixed_fraction", "fraction": 0.1},
        "risk_limits": {"max_drawdown": 0.2, "max_position_pct": 0.3},
        "cost_model": {
            "version": "fixture-cost-v1",
            "commission_rate": 0.0003,
            "sell_tax_rate": 0.0005,
            "slippage_model": "measured_spread_and_participation",
            "slippage_bps": 5,
            "market_impact_model": "square_root_participation",
            "market_impact_bps": 4,
            "evidence_refs": ["fixture://costs"],
        },
        "liquidity_capacity": {
            "adv_source": "fixture://daily-volume",
            "adv_window_days": 20,
            "max_adv_participation": 0.01,
            "capacity_notional": 1000000,
            "evidence_refs": ["fixture://capacity"],
        },
        "validation": {
            "train_window": "expanding_120_sessions",
            "purge_days": 5,
            "embargo_days": 5,
            "oos_fold_count": 3,
            "holdout_start": "2026-10-01",
            "holdout_end": "2026-12-31",
            "holdout_sealed": True,
            "holdout_excluded_from_selection": True,
        },
    }


def _candidate() -> dict:
    candidate = {
        "account_id": "paper-1", "code_version": "fixture-1", "execution_version": "next-open-v1",
        "candidate_id": "candidate-fixture-1",
        "strategy_id": "strategy-fixture-1",
        "strategy_type": "ma_cross",
        "params": {"short_period": 5, "long_period": 20},
        "tradeability_profile": _profile(),
    }
    candidate["tested_object_hash"] = build_tested_object_hash(candidate)
    candidate["execution_contract_hash"] = build_execution_contract_hash(candidate)
    return candidate


def _backtest_evidence(*, negative: bool = False) -> dict:
    daily = [(-0.001 - (index % 3) * 0.0001) if negative else (0.002 + (index % 3) * 0.0001) for index in range(240)]
    folds = []
    offset = 100
    for fold_index in range(3):
        start = offset + fold_index * 100
        end = start + 80
        fold_returns = daily[fold_index * 80 : (fold_index + 1) * 80]
        trade_ids = [f"round-trip-{fold_index}-{i}" for i in range(10)]
        trading_dates = []
        day = date(2025, 1, 1) + timedelta(days=fold_index * 120)
        while len(trading_dates) < 80:
            if day.weekday() < 5:
                trading_dates.append(day.isoformat())
            day += timedelta(days=1)
        folds.append(
            {
                "fold_id": f"fold-{fold_index + 1}",
                "train_end_index": start - 20,
                "test_start_index": start,
                "test_end_index": end,
                "trading_dates": trading_dates,
                "daily_net_returns": fold_returns,
                "round_trip_net_returns": [0.02] * 9 + [-0.005],
                "independent_trade_ids": trade_ids,
                "derived": False,
            }
        )
    family = np.column_stack(
        [
            np.asarray(daily),
            np.full(240, -0.002),
            np.full(240, -0.003),
            np.full(240, -0.004),
        ]
    ).tolist()
    return {
        "code_version": "fixture-1", "execution_version": "next-open-v1",
        "cost_model_version": "fixture-cost-v1", "liquidity_capacity": _profile()["liquidity_capacity"],
        "evidence_ref": "fixture://real-oos-backtest-evidence",
        "purge_days": 5,
        "embargo_days": 5,
        "bootstrap_block_length": 5,
        "oos_folds": folds,
        "final_holdout": {
            "access_count": 0,
            "sealed": True,
            "excluded_from_selection": True,
            "opened_for_candidate_selection": False,
            "start": "2026-10-01",
            "end": "2026-12-31",
            "start_index": 450,
            "end_index": 515,
        },
        "execution": {
            "matches_profile": True,
            "data_coverage_complete": True,
            "unmeasurable_fields": [],
            "order_fill_events": [
                {
                    "quantity": 100, "adv": 100000, "symbol": "600000",
                    "signal_date": "2025-01-02",
                    "execution_date": "2025-01-03",
                    "status": "filled",
                    "price_source": "next_session_open",
                    "fill_price": 10.1,
                    "fee_breakdown": {"commission": 1.0, "tax": 0.5, "slippage": 0.5},
                    "derived": False,
                }
            ],
            "derived": False,
        },
        "cost_scenarios": {
            "derived": False,
            "base": {"total_cost": 100.0, "evidence_ref": "fixture://base-cost"},
            "conservative": {
                "cost_multiple": 2.0,
                "total_cost": 200.0,
                "daily_net_returns": [0.001] * 240,
            },
        },
        "multiple_testing": {
            "trial_family_id": "ma", "trial_ids": list("abcd"), "registered_trial_ids": list("abcd"),
            "selected_trial_id": "a", "trading_dates": [d for f in folds for d in f["trading_dates"]],
            "benchmark_id": "cash", "benchmark_returns": [0.0] * 240,
            "cost_model_version": "fixture-cost-v1", "return_definition": "net", "frequency": "daily",
            "n_trials": 4,
            "family_net_returns": family,
            "derived": False,
        },
    }


def _paper_evidence() -> dict:
    start = date(2026, 1, 1)
    nav = 100_000.0
    observations = []
    for index in range(60):
        nav *= 1.0015 + (0.0001 if index % 2 else -0.0001)
        observations.append({"date": (start + timedelta(days=index)).isoformat(), "nav": nav, "derived": False})
    trips = [
        {
            "position_id": f"paper-position-{index}",
            "signal_source_kind": "native",
            "net_pnl": 150.0 if index < 26 else -50.0,
            "net_return": 0.015 if index < 26 else -0.005,
            "status": "closed",
            "derived": False,
        }
        for index in range(30)
    ]
    for row in observations + trips:
        row.update(account_id="paper-1", execution_version="next-open-v1", symbol="600000")
    return {
        "account_id": "paper-1", "code_version": "fixture-1", "execution_version": "next-open-v1",
        "trial_started": True,
        "evidence_track": "real",
        "candidate_hash_bound": True,
        "evidence_ref": "fixture://paper-trial-v1",
        "evidence_refs": ["paper_fill:fill-1", "paper_nav:nav-1"],
        "nav_observations": observations,
        "closed_round_trips": trips,
    }


def test_tradeability_profile_is_complete_only_with_real_a_share_operating_contract():
    result = validate_tradeability_profile(_profile())

    assert result["valid"] is True
    assert result["missing_fields"] == []
    assert len(result["profile_hash"]) == 64

    incomplete = _profile()
    incomplete["cost_model"]["evidence_refs"] = []
    assert "cost_evidence_missing" in validate_tradeability_profile(incomplete)["missing_fields"]


def test_candidate_cannot_gain_certification_from_legacy_pass_or_claimed_status():
    candidate = _candidate()
    candidate["certification_status"] = "paper_validated"
    candidate["legacy_backtest_pass"] = True

    result = build_tradeability_certificate(candidate, data_snapshot={"as_of": "2026-10-20"})

    assert result["status"] == "research_only"
    assert result["reason_codes"]
    assert result["gate_version"] == TRADEABILITY_GATE_VERSION
    assert result["derived"] is False


def test_full_real_oos_execution_and_paper_evidence_can_reach_paper_validated():
    candidate = _candidate()
    snapshot = {
        "snapshot_hash": "a" * 64,
        "snapshot_ref": "fixture://market-data-snapshot-1",
        "as_of": "2026-10-20T16:00:00+08:00",
    }
    # The positive fixture must identify its subject independently on each leg.
    baseline = build_tradeability_certificate(candidate, data_snapshot=snapshot)
    binding = {key: baseline[key] for key in (
        "candidate_id", "strategy_id", "tested_object_hash", "execution_contract_hash", "cost_model_version",
    )}
    binding.update(snapshot_hash=snapshot["snapshot_hash"], observed_at=snapshot["as_of"],
                   available_at=snapshot["as_of"])
    result = build_tradeability_certificate(
        candidate,
        data_snapshot=snapshot,
        backtest_evidence={**_backtest_evidence(), **binding},
        paper_evidence={**_paper_evidence(), **binding},
        issued_at="2026-10-20T16:00:00+08:00",
    )

    assert result["status"] == "paper_validated"
    assert result["reason_codes"] == []
    assert validate_tradeability_certificate_freshness(result, candidate, data_snapshot=snapshot)["valid"]
    altered = {**result, "paper_evidence_hash": "changed"}
    assert not validate_tradeability_certificate_freshness(altered, candidate, data_snapshot=snapshot)["valid"]
    assert result["backtest"]["oos"]["fold_count"] == 3
    assert result["backtest"]["multiple_testing"]["checks"] == {
        "dsr": True,
        "pbo": True,
        "white_reality_check": True,
        "hansen_spa": True,
    }
    assert result["paper"]["valid_trading_days"] == 60
    assert result["paper"]["closed_round_trip_count"] == 30
    assert result["paper"]["net_return_block_bootstrap"]["ci_lower"] > 0
    assert len(result["certificate_hash"]) == 64


def test_certificate_is_stale_after_candidate_parameter_change():
    candidate = _candidate()
    snapshot = {"snapshot_hash": "b" * 64, "as_of": "2026-10-20"}
    certificate = build_tradeability_certificate(candidate, data_snapshot=snapshot)
    changed = {**candidate, "params": {**candidate["params"], "short_period": 7}}

    result = validate_tradeability_certificate_freshness(
        certificate,
        changed,
        data_snapshot=snapshot,
    )

    assert result["valid"] is False
    assert "certificate_stale_tested_object_hash" in result["reason_codes"]


def test_unrelated_paper_evidence_cannot_be_certified():
    result = build_tradeability_certificate(
        _candidate(), data_snapshot={"snapshot_hash": "a"*64, "as_of": "2026-10-20T16:00+08:00"},
        backtest_evidence=_backtest_evidence(),
        paper_evidence={**_paper_evidence(), "candidate_id": "unrelated"},
        issued_at="2026-10-20T16:00+08:00",
    )
    assert result["status"] == "blocked"
    assert "paper_candidate_id_mismatch" in result["reason_codes"]


def test_legacy_claim_without_object_binding_is_pending():
    result = build_tradeability_certificate(
        _candidate(), data_snapshot={"snapshot_hash": "a"*64, "as_of": "2026-10-20T16:00+08:00"},
        backtest_evidence=_backtest_evidence(), paper_evidence=_paper_evidence(),
        issued_at="2026-10-20T16:00+08:00",
    )
    assert result["status"] == "pending_evidence"
    assert not validate_tradeability_certificate_freshness(
        result, _candidate(), data_snapshot=result["data_snapshot"])["valid"]


def test_late_or_wrong_version_cannot_be_certified():
    issued = "2026-10-20T16:00+08:00"
    result = build_tradeability_certificate(
        _candidate(), data_snapshot={"snapshot_hash": "a" * 64, "as_of": issued},
        backtest_evidence={**_backtest_evidence(), "execution_contract_hash": "wrong"},
        paper_evidence={**_paper_evidence(), "available_at": "2026-10-20T16:01+08:00"},
        issued_at=issued,
    )
    assert result["status"] == "blocked"
    assert {"paper_available_at_late", "backtest_execution_contract_hash_mismatch"} <= set(result["reason_codes"])


def test_certificate_dual_receipt_replay_and_partial_write(tmp_path):
    import asyncio
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.application.certificate_handoff import bind_cycle_evidence

    candidate = _candidate()
    candidate.update(dispatch_id="D", task_id="T", trial_id="trial", trial_family="family", column_id="col")
    cutoff = "2026-10-20T16:00:00+08:00"
    snapshot = dict(snapshot_hash="a"*64, as_of=cutoff, exchange="XSHG", timezone_name="Asia/Shanghai",
                    calendar_version="cn", sessions=["2026-10-20"])
    base = build_tradeability_certificate(candidate, data_snapshot=snapshot, issued_at=cutoff)
    binding = {key: base[key] for key in ("candidate_id", "strategy_id", "tested_object_hash",
                                        "execution_contract_hash", "cost_model_version")}
    binding.update(snapshot_hash=snapshot["snapshot_hash"], source_at=cutoff, observed_at=cutoff, available_at=cutoff)
    candidate["tradeability_backtest_evidence"] = {**_backtest_evidence(), **binding}
    candidate["tradeability_paper_evidence"] = {**_paper_evidence(), **binding}

    async def run():
        db = SQLiteAdapter(path=tmp_path / "dual.sqlite")
        try:
            await db.initialize()
            class Interrupt:
                async def deliver_factory_evidence(self, evidence, **options):
                    if evidence.to_dict()["evidence_type"] == "paper":
                        raise TimeoutError()
                    return await db.factory.deliver_factory_evidence(evidence, **options)

            ids = []
            for repo in (Interrupt(), db, db):
                cert = build_tradeability_certificate(candidate, data_snapshot=snapshot, issued_at=cutoff,
                    paper_evidence=candidate["tradeability_paper_evidence"])
                assert cert["status"] == "paper_validated", cert["reason_codes"]
                failures = []
                await bind_cycle_evidence(repo, candidate, snapshot, cert, run_id="run", read_only=False, failures=failures)
                receipts = cert["evidence_handoffs"]
                ids.append(receipts["backtest"]["receipt_id"])
                rows = await db.list_strategy_factory_run_artifacts("run")
                if isinstance(repo, Interrupt):
                    assert cert["status"] == "pending_evidence" and failures and len(rows) == 1
                else:
                    assert not failures and len(rows) == 2
                    assert cert["status"] == "paper_validated", receipts
                    assert validate_tradeability_certificate_freshness(cert, candidate, data_snapshot=snapshot)["valid"]
            assert len(set(ids)) == 1
        finally:
            await db.close()
    asyncio.run(run())


def test_paper_certificate_rejects_proxy_or_unattributed_round_trips():
    from strategy_factory.application.certificate_checks import check_binding

    for source in ("proxy","reconstructed","manual","unknown",None):
        row={"account_id":"a","execution_version":"e","symbol":"600000","signal_source_kind":source}
        identity={"execution_version":"e","account_id":"a","code_version":"c"}
        errors=check_binding(identity,{},dict(identity,closed_round_trips=[row]),{"universe":{"symbols":["600000"]}})
        assert "paper_signal_not_native" in errors

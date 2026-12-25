"""Run the filter with deterministic local data and no runtime services."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def _candidate(short=5):
    return {"strategy_type": "ma_cross", "params": {"short_period": short, "long_period": 20},
            "target_symbols": ["600519"]}


@pytest.mark.asyncio
async def test_backtest_filter_groups_work_and_preserves_per_candidate_audit_in_input_order(monkeypatch):
    from strategy_factory.application import backtest_filter as module

    subject = module.BacktestFilter()
    subject.enable_candidate_recording()
    monkeypatch.setattr(module, "get_backtest_engine_class", lambda: object)
    calls = []

    async def score(candidate, db, engine):
        short = candidate["params"]["short_period"]
        calls.append(short)
        if short == 6:
            raise ValueError("malformed")
        return {
            "passed": True, "reason_code": "passed", "code_run_count": 1,
            "metrics": {"sharpe_ratio": 1.0, "trades_count": 3},
            "layers": {"target": {"metrics": {"equity_curve": [1, 2, 3]}}},
            "oos_validation": {"status": "measured", "total_return": 0.0},
        }

    monkeypatch.setattr(subject, "_test_one", score)
    inputs = [_candidate(), _candidate(6), _candidate()]
    db = SimpleNamespace(get_klines=AsyncMock(return_value=[]))
    passed = await subject.filter(inputs, db)
    db.get_klines.assert_awaited_once_with("600519", limit=500)
    assert calls == [5, 6]
    assert passed[0] is inputs[0] and passed[1] is inputs[2]
    assert inputs[1]["backtest_outcome"]["reason_code"] == "candidate_exception"
    report = subject.get_last_report()["summary"]
    assert (report["input_count"], report["passed_count"], report["failed_count"]) == (3, 2, 1)
    # Reuse flags are currently retained only on the full recording.
    assert report["shared_result_reused_count"] == report["shared_result_group_count"] == 0
    assert report["failed_reason_counts"] == {"candidate_exception": 1}
    recorded = subject.get_candidate_recording_results()
    assert [item["candidate_index"] for item in recorded] == [0, 1, 2]
    assert [item["backtest_outcome"]["shared_result_reused"] for item in recorded] == [False, False, True]
    assert recorded[0]["backtest_metrics"]["target_layer_oos_return"] == 0.0
    assert recorded[1]["backtest_metrics"]["target_layer_oos_return"] is None
    recorded[0]["backtest_metrics"]["target_layer_metrics"]["equity_curve"].append(4)
    assert recorded[2]["backtest_metrics"]["target_layer_metrics"]["equity_curve"] == [1, 2, 3]


@pytest.mark.asyncio
async def test_backtest_filter_outer_cancellation_aborts_before_recording(monkeypatch):
    from strategy_factory.application import backtest_filter as module

    subject = module.BacktestFilter()
    subject.enable_candidate_recording()
    monkeypatch.setattr(module, "get_backtest_engine_class", lambda: object)
    started = asyncio.Event()

    async def score(candidate, db, engine):
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(subject, "_test_one", score)
    db = SimpleNamespace(get_klines=AsyncMock(return_value=[]))
    task = asyncio.create_task(subject.filter([_candidate()], db))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert subject.get_candidate_recording_results() == []
    assert subject.get_last_report()["summary"]["input_count"] == 0


@pytest.mark.asyncio
async def test_backtest_filter_timeout_and_insufficient_history_release_single_code_slot(monkeypatch):
    from strategy_factory.application import backtest_filter as module

    subject = module.BacktestFilter()
    codes = ["600519", "002415", "000333"]
    subject._kline_cache = {codes[0]: [{}] * 100, codes[1]: [{}], codes[2]: [{}] * 100}
    subject._kline_cache_errors = {codes[1]: "no_data"}
    calls = []

    async def run_thread(fn, code, *args):
        calls.append(code)
        if code == codes[0]:
            await asyncio.Future()
        return {"success": False, "error": "runtime_failure"}

    monkeypatch.setattr(module, "_get_strategy_factory_package", lambda: SimpleNamespace(
        asyncio=SimpleNamespace(to_thread=run_thread),
    ))
    monkeypatch.setattr(module, "BACKTEST_CODE_TIMEOUT_SEC", 0.01)
    monkeypatch.setattr(module, "BACKTEST_CODE_CONCURRENCY", 1)
    monkeypatch.setattr(subject, "_resolve_backtest_plan", lambda c: (codes, codes, [], "explicit", "target_only"))
    result = await asyncio.wait_for(
        subject._test_one(_candidate(), object(), SimpleNamespace(run_backtest=object())), timeout=2,
    )
    assert calls == [codes[0], codes[2]]
    assert result["reason_code"] == "insufficient_samples"
    assert result["failed_codes"] == [
        {"code": codes[0], "reason": "timeout", "layer": "target"},
        {"code": codes[2], "reason": "runtime_failure", "layer": "target"},
    ]
    assert result["skipped_codes"] == [{"code": codes[1], "reason": "no_data", "available": 1, "layer": "target"}]
    assert result["kline_cache_hit_count"] == result["code_run_count"] == 3
    assert result["target_quality_summary"] and result["backtest_metrics_contract_status"] == "present"


def test_backtest_filter_standalone_evidence_retains_bounds_and_missing_measurements():
    from strategy_factory.application.screening.evidence import ScreeningEvidence

    evidence = ScreeningEvidence()
    payload = {
        "metrics": {"total_return": 0.03, "trades_count": 5, "sharpe_ratio": 1.0},
        "layers": {"target": {"metrics": {"profit_factor": None, "total_return": 0.02}}},
        "primary_layer": "target",
        "failed_codes": [{"code": str(i)} for i in range(14)],
        "equity_curve": list(range(20)),
    }
    compact = evidence._compact_backtest_result_payload(payload)
    assert len(compact["failed_codes"]) == 12
    assert compact["failed_codes_count"] == 14 and compact["dropped_heavy_fields"] == ["equity_curve"]
    metrics = evidence._derive_trade_validation_metrics({}, payload)
    assert metrics["target_layer_oos_return"] is None and metrics["target_backtest_return"] == 0.02
    assert metrics["parameter_perturbation_trade_stability"] is None
    assert metrics["event_window_hit_ratio"] is None
    assert evidence._build_backtest_metrics_contract({}, payload)["profit_factor"] is None


@pytest.mark.parametrize(
    ("drawdown", "trades", "expected", "reason"),
    [(0.30, 3, True, "passed"), (0.31, 3, False, "mdd="), (0.30, 2, False, "trades=")],
)
def test_backtest_filter_adaptive_hard_limits_override_strong_otherwise_passing_metrics(
    drawdown, trades, expected, reason,
):
    from strategy_factory.application.screening.decisions import ScreeningDecisions

    metrics = {
        "max_drawdown": drawdown, "trades_count": trades, "sharpe_ratio": 1.4,
        "total_return": 0.25, "win_rate": 0.5, "profit_factor": 1.9,
    }
    result = ScreeningDecisions()._adaptive_decision(
        {"passed": False}, metrics, [{"benchmark_return": 0.15}],
        {"mdd_max": 0.3, "trades_min": 3, "sharpe_min": 0.5},
    )
    assert result["passed"] is expected
    assert result["metrics"]["adaptive_gate_2"]["passed_absolute"] is True
    assert result["metrics"]["adaptive_gate_2"]["quality_score"] == 18
    assert result["metrics"]["adaptive_gate_2"]["regime"] == "bull"
    if expected:
        assert result["reason_code"] == reason
    else:
        assert reason in result["reason"]
        assert result["failed_metric"]["field"] == "adaptive_score"


@pytest.mark.asyncio
async def test_backtest_filter_code_execution_cancellation_propagates_and_releases_cache_owner():
    from strategy_factory.application.screening.execution import CodeExecution

    db = SimpleNamespace(get_klines=AsyncMock(side_effect=asyncio.CancelledError("shutdown")))
    cache = {}
    execution = CodeExecution(
        factory_pkg=object(), candidate=_candidate(), db=db, engine=object(), target_set={"600519"},
        assumptions_kwargs={}, kline_cache=cache, kline_cache_errors={}, resolve_params=dict, timeout=lambda: 1.0,
    )
    with pytest.raises(asyncio.CancelledError, match="shutdown"):
        await execution.run_one("600519")
    assert cache == {}


def test_backtest_filter_code_aggregation_preserves_layer_order_and_failure_diagnostics():
    from strategy_factory.application.screening.execution import collect_code_runs

    runs = collect_code_runs([
        {"code": "a", "status": "success", "layer": "representative", "data": {"value": 1}, "run_ms": 1.5},
        {"code": "b", "status": "failed", "layer": "target", "reason": "timeout", "cache_hit": True},
        {"code": "c", "status": "success", "layer": "target", "data": {"value": 2}, "run_ms": 2.25},
        {"code": "d", "status": "skipped", "reason": "insufficient_klines", "available": 9},
    ], lambda item: {**item, "merged": True})
    assert runs.successful_codes == ["a", "c"]
    assert runs.layer_successful_codes == {"representative": ["a"], "target": ["c"]}
    assert runs.layer_results["target"] == [{"value": 2, "merged": True}]
    assert runs.failed_codes == [{"code": "b", "layer": "target", "reason": "timeout"}]
    assert runs.skipped_codes[0]["available"] == 9
    assert runs.code_run_ms_total == 3.75 and runs.kline_cache_hit_count == 1


@pytest.mark.parametrize(
    ("focus", "expected_layer", "expected_count"),
    [("event_target_only", "target", 0), ("broad_generalization", "combined", 1),
     ("target_plus_representative", "combined", 1)],
)
def test_backtest_filter_primary_layer_never_substitutes_representative_event_samples(
    focus, expected_layer, expected_count,
):
    from strategy_factory.application.screening.layers import select_primary_layer

    combined = [{"code": "600519", "sharpe_ratio": 1.0}]
    metrics = {"sharpe_ratio": 1.0}
    selected = select_primary_layer(focus, {"target": [], "representative": combined}, combined, {}, metrics)
    assert selected.name == expected_layer
    assert len(selected.results) == expected_count
    assert selected.metrics is metrics
    assert selected.sample_audit == combined[0]

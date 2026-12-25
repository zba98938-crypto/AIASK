"""Behavior at the staged generation, skip and local fallback boundaries."""
import pytest

from akshare_mcp.services.strategy_stages import StageResult, get_stage_registry


@pytest.mark.asyncio
@pytest.mark.parametrize(("mood", "families"), [
    (30, ["margin_divergence", "ma_cross", "momentum"]),
    (75, ["ma_cross", "momentum", "volatility_breakout", "north_capital_track"]),
])
async def test_local_templates_respect_market_and_research_allow_list(mood, families):
    fallback = get_stage_registry()["strategy_generation"].fallback_fn
    inputs = {"confirmations": [
        {"symbol": code, "theme_code": "chip_domestic", "confirmed": True}
        for code in ["600030", "600601"]
    ]}
    snapshot = {"fear_greed_index": mood, "north_fund": {"net_inflow": 100 if mood > 50 else -100}}
    result = await fallback(None, inputs, snapshot)
    assert [row["strategy_type"] for row in result["candidates"]] == families
    task = {"task_source": "snapshot", "validation_focus": "candidate_target_only",
            "allowed_strategy_types": ["ma_cross"], "target_symbols": ["600030", "600601"]}
    filtered = await fallback(None, {**inputs, "research_task": task}, snapshot)
    selected, = filtered["candidates"]
    assert selected["strategy_type"] == "ma_cross"
    assert selected["target_symbols"] == ["600030", "600601"]
    assert selected["research_task"] == task


def test_provider_report_excludes_skips_from_attempts_and_keeps_first_error():
    from akshare_mcp.services.strategy_generation.requests import build_stage_request_report

    stages = {
        "local": StageResult("local", {}, error="Unavailable: missing history"),
        "cooldown": StageResult("cooldown", {}, llm_attempted=True, used_fallback=True,
                                llm_error_metrics={"status": "cooldown_skip", "attempt_count": 8}),
        "retry": StageResult("retry", {}, llm_attempted=True, used_fallback=True,
                             llm_error="Later", llm_error_metrics={"attempt_count": 2}, elapsed_sec=0.3),
        "ok": StageResult("ok", {}, llm_attempted=True, elapsed_sec=0.7),
    }
    report = build_stage_request_report(stages, selected_count=1, pipeline_error=None, provider="p", model="m")
    assert report["status"] == "succeeded"
    assert report["last_error_type"] == "Unavailable"
    assert report["last_error"] == "Unavailable: missing history"
    assert report["elapsed_seconds"] == 1
    assert [row["stage_id"] for row in report["requests"]] == ["cooldown", "retry", "ok"]
    assert [row["request_metrics"]["attempt_count"] for row in report["requests"]] == [0, 2, 1]
    assert report["cooldown_skip_count"] == 1
    assert report["real_request_count"] == 2
    assert report["network_request_count"] == 3
    assert report["effective_response_ratio"] == 0.5


@pytest.mark.parametrize(("selected", "error", "expected"), [
    (2, None, "fallback_only"), (0, "pipeline error", "failed"), (0, None, "skipped"),
])
def test_unattempted_pipeline_distinguishes_fallback_failure_and_skip(selected, error, expected):
    from akshare_mcp.services.strategy_generation.requests import build_stage_request_report

    report = build_stage_request_report({}, selected_count=selected, pipeline_error=error, provider=None, model=None)
    assert report["status"] == expected
    assert report["fallback_count"] == selected
    assert report["network_request_count"] == 0


@pytest.mark.parametrize("conservative,lookback,threshold", [(True, 30, 0.03), (False, 20, 0.025)])
def test_breakout_matches_requested_order_and_uses_consistent_dsl_parameters(conservative, lookback, threshold):
    from akshare_mcp.services.strategy_generation.templates import _breakout_template, _build_trend_templates

    inputs = ("芯片", "chip_domestic", ["600601"], {"mode": "target"})
    breakout = _breakout_template(*inputs, conservative)
    assert breakout["params"] == {"lookback": lookback, "threshold": threshold}
    roc = breakout["dsl"]["entry"]["all"][0]
    assert roc["left"]["window"] == lookback and roc["right"]["value"] == threshold
    candidates = _build_trend_templates(
        *inputs, conservative=conservative, include_breakout=True, prefer_breakout_first=True, disable_momentum=True,
    )
    assert candidates[0] == breakout
    assert [item["strategy_type"] for item in candidates] == ["volatility_breakout", "ma_cross"]


def test_pipeline_conversion_uses_host_normalizer(monkeypatch):
    from akshare_mcp.services import _strategy_generators_generate as host
    from akshare_mcp.services.strategy_generators import LLMProxyStrategyGenerator

    def reject(row):
        row["_generator_normalize_reject_reason"] = "rejected_by_host"
        return None

    monkeypatch.setattr(host, "_normalize_snapshot_pipeline_candidate", reject)
    row = {"strategy_type": "ma_cross"}
    assert LLMProxyStrategyGenerator._pipeline_candidate_to_spec(row, {}) is None
    assert row["_generator_normalize_reject_reason"] == "rejected_by_host"

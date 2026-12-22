"""Lock the differences between direct rules and locally generated fallback specs."""

from __future__ import annotations

import pytest


def test_generator_templates_keep_distinct_evidence_and_execution_contracts():
    from akshare_mcp.services import _strategy_generators_specs as fallback
    from akshare_mcp.services import strategy_generators as direct

    assert direct.rule_template("quality_factor") == {}
    quality = fallback.local_template("quality_factor")
    assert quality["template_generation_profile"] == "conservative_quality"
    for module, extended in [(direct, False), (fallback, True)]:
        lookup = module.local_template if extended else module.rule_template
        template = lookup("momentum")
        assert template["holding_horizon"]["max_days"] == 42
        bundle = module.semantic_contract(
            "momentum",
            local_fallback=extended,
            strategy_name="candidate",
            description="test",
            source="snapshot",
            regime="neutral",
            fg=48,
            factor_summary={"top_factor_names": ["turnover"]},
            target_symbols=["600519"],
            holding_horizon=template["holding_horizon"],
            risk_rules=template["risk_rules"],
            template_contract=template,
        )
        context, selected, risk = bundle["evidence_chain"]["evidences"]
        assert ("support_metric" in context) is extended
        assert ("support_metric" in risk) is extended
        assert ("holding_horizon" in selected["support_metric"]) is extended
        assert bundle["prediction_contract"]["direction"] == "neutral"
        template["holding_horizon"].clear()
        assert lookup("momentum")["holding_horizon"]["max_days"] == 42


@pytest.mark.parametrize("fg", [25, 50, 75])
def test_direct_rules_keep_contract_and_map_to_candidates(fg):
    from akshare_mcp.services.strategy_generators import RuleStrategyGenerator
    from akshare_mcp.services.strategy_spec import StrategySpec

    candidates = RuleStrategyGenerator().generate({"fear_greed_index": fg}, limit=3, preferred_types=["momentum"])
    assert len(candidates) == 3
    first, *rest = candidates
    assert isinstance(first, StrategySpec)
    assert first.strategy_type == "momentum"
    payload = first.to_candidate(source="rule", experiment_id="rule-contract-test")
    assert payload["strategy_type"] == first.strategy_type
    assert payload["experiment_id"] == "rule-contract-test"
    assert payload["params"]["holding_horizon"]["max_days"] == 42
    assert all(item.strategy_type != "momentum" for item in rest)

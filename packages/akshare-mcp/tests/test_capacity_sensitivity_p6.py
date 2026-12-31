from akshare_mcp.services.cost_model import build_capacity_sensitivity_report


def test_capacity_report_compares_size_cost_cash_and_concentration_with_explicit_inputs():
    base = {
        "orders": [
            {"strategy_id": "a", "notional": 10000, "adv_notional": 10000000, "side": "buy", "sector": "tech", "style": "growth"},
            {"strategy_id": "b", "notional": 10000, "adv_notional": 10000000, "side": "sell", "sector": "tech", "style": "growth"},
        ]
    }
    report = build_capacity_sensitivity_report(
        [{"name": name, "orders": [{**order, "notional": order["notional"] * scale} for order in base["orders"]]}
         for name, scale in (("small", 1), ("medium", 10), ("large", 100))],
        cost_inputs={"commission_rate": .0003, "minimum_commission": 5, "stamp_tax_rate": .001,
                     "transfer_fee_rate": .00001, "spread_bps": 2, "impact_bps": 5},
        shared_cash=150000, max_participation_rate=.05, concentration_limits={"sector:tech": .75},
    )
    small, medium, large = report["scenarios"]
    assert [small["total_notional"], medium["total_notional"], large["total_notional"]] == [20000, 200000, 2000000]
    assert small["estimated_cost"] > 0 and small["cost_status"] == "estimated"
    assert small["orders"][1]["costs"]["stamp_tax"] > 0
    assert small["capacity_status"] == "within_capacity"
    assert medium["capacity_status"] == "within_capacity"
    assert large["capacity_status"] == "blocked"
    assert medium["concentration_breaches"]["sector:tech"] == 1.0
    assert medium["cash_status"] == "insufficient_cash"


def test_unconfirmed_fees_or_capacity_are_unknown_and_fail_closed():
    result = build_capacity_sensitivity_report(
        [{"name": "unconfirmed", "orders": [{"notional": 5000, "sector": "unknown"}]}],
        cost_inputs=None, shared_cash=None, max_participation_rate=.05,
    )["scenarios"][0]
    assert result["cost_status"] == "unknown"
    assert result["estimated_cost"] is None
    assert result["capacity_status"] == "blocked"
    assert result["cash_status"] == "unknown"

import pandas as pd
import pytest

from akshare_mcp.services.factor_effect_package import build_factor_effect_package


def observations():
    rows = []
    for day, shift in [("2026-01-01", 0), ("2026-01-02", 0), ("2026-01-03", 1), ("2026-01-04", 1)]:
        for security in range(10):
            factor = float(security + shift)
            if day == "2026-01-03" and security in (0, 9):
                factor = float(9 - security)
            rows.append({"date": day, "security": f"S{security}", "factor": factor,
                "forward_return": factor / 100, "industry": "small" if security < 8 else "large",
                "market_cap": 100 + security})
    return pd.DataFrame(rows)


def test_effect_package_is_signed_costed_and_version_bound():
    data = observations()
    benchmark = {day: .01 for day in data.date.unique()}
    long = build_factor_effect_package(data, candidate_version="candidate:v7", direction=1,
        benchmark_return_by_date=benchmark, cost_bps_per_turnover=10, groups=5)
    short = build_factor_effect_package(data, candidate_version="candidate:v7", direction=-1,
        benchmark_return_by_date=benchmark, cost_bps_per_turnover=10, groups=5)
    assert long["contract"]["candidate_version"] == "candidate:v7"
    assert long["package_id"] != short["package_id"]
    assert long["summary"]["signed_rank_ic"]["mean"] == pytest.approx(1)
    assert short["summary"]["signed_rank_ic"]["mean"] == pytest.approx(-1)
    assert long["by_date"][0]["raw_rank_ic"] == pytest.approx(long["by_date"][0]["signed_rank_ic"])
    assert long["by_date"][2]["cost_return"] > 0
    assert long["by_date"][2]["net_return"] < long["by_date"][2]["long_short_return"]
    assert long["by_date"][2]["net_increment_vs_benchmark"] is not None
    assert long["by_date"][1]["industry_max_share"] == pytest.approx(.8)
    assert long["by_date"][1]["size_factor_correlation"] is not None
    assert "group_1_return" in long["by_date"][1] and "group_5_turnover" in long["by_date"][1]
    assert long["summary"]["ic_interval"]["lower_95"] <= 1
    assert long["summary"]["ic_interval"]["upper_95"] >= 1


def test_effect_package_counts_low_coverage_and_rejects_duplicate_rows():
    data = observations()
    data.loc[data.date == "2026-01-01", "factor"] = None
    package = build_factor_effect_package(data, candidate_version="candidate:v1", groups=5)
    assert package["by_date"][0]["valid_n"] == 0
    assert package["by_date"][0]["coverage"] == 0
    duplicate = pd.concat([data, data.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate_or_missing_security"):
        build_factor_effect_package(duplicate, candidate_version="candidate:v1")

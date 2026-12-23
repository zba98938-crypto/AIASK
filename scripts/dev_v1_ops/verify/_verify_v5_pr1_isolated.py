#!/usr/bin/env python3
"""用固定输入核对多重检验指标及质量报告的字段保留，不运行工厂。"""
from __future__ import annotations

import json
from pathlib import Path
import sys


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from _integration_paths import inject_source_paths

    inject_source_paths(Path(__file__).resolve().parents[3])
    from strategy_factory.api.quality_reporting import normalize_quality_gate_result, preview_run_correction

    strategy = {
        "id": "test_v5_pr1_001",
        "strategy_id": "test_v5_pr1_001",
        "name": "test_strategy_for_v5_pr1",
        "strategy_type": "momentum",
        "parameters": {"window": 20},
    }
    profile = {
        "profile": "trade_validation",
        "validation_focus": "target_plus_representative",
    }
    # normalized 模拟从 quality_gate 出来的真实结构
    normalized = {
        "passed": True,
        "post_cost_sharpe": 0.85,  # 触发 observed_score=0.85
        "wf_ic_ir": 0.42,
        "trade_count": 12,
        "max_drawdown": -0.18,
        "attempt_adjustment": {
            "attempt_count": 5,
            "penalty": 0.02,
            "cohort_effective_trials": 4.5,
        },
    }
    # 模拟 walk_forward 序列:5 个 fold 的 oos_sharpe
    validation_report = {
        "walk_forward": {
            "fold_results": [
                {"oos_sharpe": 0.7},
                {"oos_sharpe": 0.9},
                {"oos_sharpe": 1.1},
                {"oos_sharpe": 0.4},
                {"oos_sharpe": 0.8},
            ]
        }
    }
    # backtest_metrics 不带 family_returns(模拟生产中常见情况)
    backtest_metrics = {
        "metrics_version": "test_v1",
        "annual_return": 0.15,
        "sharpe": 0.85,
    }
    result = preview_run_correction(
        strategy, profile, normalized,
        validation_report=validation_report, backtest_metrics=backtest_metrics,
    )
    print(json.dumps(result, indent=2, default=str, ensure_ascii=False))
    merged = normalize_quality_gate_result({**normalized, **result})
    if result.get("multiple_testing_inject_status") != "ok" or not result.get("multiple_testing_mode"):
        print("FAIL 未取得可核对的多重检验结果")
        return 1
    for key in ("multiple_testing_mode", "deflated_sharpe_ratio"):
        if key not in merged or merged[key] != result.get(key):
            print(f"FAIL 质量报告合并时丢失字段 {key}")
            return 1
    print("PASS 样例的多重检验指标已保留在质量报告中")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

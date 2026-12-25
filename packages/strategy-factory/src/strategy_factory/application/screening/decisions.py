"""Evidence requirements followed by adaptive scoring and hard risk limits."""

from __future__ import annotations

import math
from typing import Any

from ..backtest_trades import TradeProfileMetrics
from .metrics import _optional_finite_float


class ScreeningDecisions(TradeProfileMetrics):
    @staticmethod
    def _build_failed_metric(field: str, operator: str, threshold: Any, actual: Any, label: str) -> dict:
        return {
            "field": field,
            "operator": operator,
            "threshold": threshold,
            "actual": actual,
            "label": label,
        }

    def _evidence_failure(
        self,
        base_result: dict,
        *,
        has_explicit_research_task: bool,
        target_weight_scheme: str,
        primary_successful_codes: list[str],
        primary_metrics_payload: dict | None,
        research_task: dict,
        event_window_metrics: dict | None,
    ) -> dict | None:
        required_sample_count = base_result["required_sample_count"]
        sample_count = base_result["sample_count"]
        if (
            has_explicit_research_task
            and target_weight_scheme != "single_name"
            and len(primary_successful_codes) > 1
            and not bool((primary_metrics_payload or {}).get("portfolio_engine_used"))
        ):
            return {
                **base_result,
                "reason_code": "portfolio_engine_required",
                "reason": "多标的验证未获得真实组合回测结果",
                "failed_metric": self._build_failed_metric(
                    "portfolio_backtest_coverage",
                    "<",
                    1.0,
                    round(float(base_result.get("portfolio_backtest_coverage") or 0.0), 4),
                    "组合回测覆盖度",
                ),
            }

        if (
            str(research_task.get("task_source") or "").strip().lower() == "event_driven"
            and bool((event_window_metrics or {}).get("event_audit_incomplete"))
        ):
            return {
                **base_result,
                "reason_code": "event_audit_incomplete",
                "reason": "事件验证仅有最小样本代理，缺少正式事件审计证据",
                "failed_metric": self._build_failed_metric(
                    "event_audit_incomplete",
                    "==",
                    False,
                    bool((event_window_metrics or {}).get("event_audit_incomplete")),
                    "事件审计完整性",
                ),
            }

        if (
            str(research_task.get("task_source") or "").strip().lower() == "event_driven"
            and not bool((event_window_metrics or {}).get("traceable_to_event_samples"))
        ):
            return {
                **base_result,
                "reason_code": "event_samples_required",
                "reason": "事件验证缺少可追溯事件样本",
                "failed_metric": self._build_failed_metric(
                    "event_sample_count",
                    ">",
                    0,
                    int((event_window_metrics or {}).get("event_sample_count") or 0),
                    "事件样本数",
                ),
            }

        if sample_count < required_sample_count:
            return {
                **base_result,
                "reason_code": "insufficient_samples",
                "reason": f"有效样本 {sample_count} 小于要求 {required_sample_count}",
                "failed_metric": self._build_failed_metric("sample_count", "<", required_sample_count, sample_count, "有效样本数"),
            }
        return None

    def _benchmark_regime(self, primary_results: list[dict], thresholds: dict) -> tuple[float | None, str, float]:
        # 基准收益估算（从回测结果中提取）
        benchmark_returns_g2 = []
        for pr in primary_results:
            pr_data = pr
            bh = pr_data.get("buy_hold_return")
            if bh is None:
                bh = pr_data.get("benchmark_return")
            benchmark_value = self._finite_float(bh, default=float("nan"))
            if math.isfinite(benchmark_value):
                benchmark_returns_g2.append(benchmark_value)
        avg_benchmark_return_g2 = (
            sum(benchmark_returns_g2) / len(benchmark_returns_g2)
            if benchmark_returns_g2
            else None
        )

        # Missing benchmark data must not silently imply a neutral market.
        if avg_benchmark_return_g2 is None:
            regime_g2 = "unknown"
            regime_sharpe_min_g2 = thresholds["sharpe_min"]
        elif avg_benchmark_return_g2 > 0.10:
            regime_g2 = "bull"
            regime_sharpe_min_g2 = thresholds["sharpe_min"]
        elif avg_benchmark_return_g2 < -0.05:
            regime_g2 = "bear"
            regime_sharpe_min_g2 = -0.30
        else:
            regime_g2 = "neutral"
            regime_sharpe_min_g2 = 0.05
        return avg_benchmark_return_g2, regime_g2, regime_sharpe_min_g2

    @staticmethod
    def _trade_quality(avg: dict) -> tuple[float, float | None, float]:
        # 软预筛:把 win_rate / profit_factor 纳入多维评分(observe-first 宽进下不硬淘汰,
        # 让交易质量双低的候选评分自然被压低、更难达 50 分线)。
        # 仅在指标真实可得(present_real)时计分;缺数据(0/无交易)不加不减,避免误伤缺数据候选。
        strategy_win_rate = float(avg.get("win_rate", 0) or 0)
        strategy_profit_factor = _optional_finite_float(avg.get("profit_factor"))
        quality_score_g2 = 0.0
        if strategy_win_rate > 0:
            if strategy_win_rate >= 0.45:
                quality_score_g2 += 10
            elif strategy_win_rate >= 0.38:
                quality_score_g2 += 6
            elif strategy_win_rate >= 0.30:
                quality_score_g2 += 2
        if strategy_profit_factor is not None and strategy_profit_factor > 0:
            if strategy_profit_factor >= 1.8:
                quality_score_g2 += 8
            elif strategy_profit_factor >= 1.3:
                quality_score_g2 += 5
            elif strategy_profit_factor >= 1.0:
                quality_score_g2 += 2
        return strategy_win_rate, strategy_profit_factor, quality_score_g2

    def _adaptive_decision(
        self, base_result: dict, avg: dict, primary_results: list[dict], thresholds: dict,
    ) -> dict:
        strategy_sharpe = float(avg.get("sharpe_ratio", 0))
        strategy_return = float(avg.get("total_return", 0))
        strategy_trades = float(avg.get("trades_count", 0))
        strategy_mdd = abs(float(avg.get("max_drawdown", 0)))
        avg_benchmark_return_g2, regime_g2, regime_sharpe_min_g2 = self._benchmark_regime(primary_results, thresholds)

        # 超额 Sharpe
        benchmark_sharpe_g2 = avg_benchmark_return_g2 * 4.0 if avg_benchmark_return_g2 is not None else None
        excess_sharpe_g2 = strategy_sharpe - benchmark_sharpe_g2 if benchmark_sharpe_g2 is not None else None

        # 多维度评分
        multi_score_g2 = 0.0
        excess_return_g2 = strategy_return - avg_benchmark_return_g2 if avg_benchmark_return_g2 is not None else None
        if excess_return_g2 is not None and excess_return_g2 > 0.05:
            multi_score_g2 += 30
        elif excess_return_g2 is not None and excess_return_g2 > 0.0:
            multi_score_g2 += 20
        elif excess_return_g2 is not None and excess_return_g2 > -0.03:
            multi_score_g2 += 10
        if strategy_trades >= thresholds["trades_min"] and strategy_sharpe > -1.0:
            multi_score_g2 += 25
        elif strategy_trades >= 1:
            multi_score_g2 += 10
        if strategy_mdd < thresholds["mdd_max"] * 0.5:
            multi_score_g2 += 20
        elif strategy_mdd < thresholds["mdd_max"]:
            multi_score_g2 += 12
        if excess_sharpe_g2 is not None and excess_sharpe_g2 >= 0.20:
            multi_score_g2 += 15
        elif excess_sharpe_g2 is not None and excess_sharpe_g2 >= 0.0:
            multi_score_g2 += 8
        if thresholds["trades_min"] <= strategy_trades <= 80:
            multi_score_g2 += 10

        strategy_win_rate, strategy_profit_factor, quality_score_g2 = self._trade_quality(avg)
        multi_score_g2 += quality_score_g2

        # 综合判定（任一通过即可）
        passed_absolute_g2 = strategy_sharpe >= thresholds["sharpe_min"]
        passed_relative_g2 = excess_sharpe_g2 is not None and excess_sharpe_g2 >= 0.15
        passed_regime_g2 = avg_benchmark_return_g2 is not None and strategy_sharpe >= regime_sharpe_min_g2
        passed_multi_g2 = multi_score_g2 >= 50
        gate_2_passed = passed_absolute_g2 or passed_relative_g2 or passed_regime_g2 or passed_multi_g2

        # 硬约束
        if strategy_mdd > thresholds["mdd_max"]:
            gate_2_passed = False
        if strategy_trades < thresholds["trades_min"]:
            gate_2_passed = False

        avg["adaptive_gate_2"] = {
            "regime": regime_g2,
            "benchmark_return": avg_benchmark_return_g2,
            "benchmark_available": avg_benchmark_return_g2 is not None,
            "benchmark_unavailable_reason": "missing_benchmark_return" if avg_benchmark_return_g2 is None else None,
            "multi_score": round(multi_score_g2, 1),
            "quality_score": round(quality_score_g2, 1),
            "win_rate": round(strategy_win_rate, 4),
            "profit_factor": None if strategy_profit_factor is None else round(strategy_profit_factor, 4),
            "passed_absolute": passed_absolute_g2,
            "passed_relative": passed_relative_g2,
            "passed_regime": passed_regime_g2,
            "passed_multi": passed_multi_g2,
        }

        if not gate_2_passed:
            reason_parts = []
            if strategy_mdd > thresholds["mdd_max"]:
                reason_parts.append(f"mdd={strategy_mdd:.4f}>{thresholds['mdd_max']}")
            elif strategy_trades < thresholds["trades_min"]:
                reason_parts.append(f"trades={strategy_trades:.0f}<{thresholds['trades_min']}")
            else:
                reason_parts.append(f"sharpe={strategy_sharpe:.4f},regime={regime_g2},score={multi_score_g2:.0f}")
            return {
                **base_result,
                "reason_code": "adaptive_gate_2_failed",
                "reason": f"自适应评估未通过: {';'.join(reason_parts)}",
                "metrics": avg,
                "failed_metric": self._build_failed_metric("adaptive_score", "<", 50, round(multi_score_g2, 1), "自适应综合评分"),
            }

        return {
            **base_result,
            "passed": True,
            "reason_code": "passed",
            "reason": "通过初筛回测",
            "metrics": avg,
        }

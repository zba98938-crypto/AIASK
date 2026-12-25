"""受项目路径约束的 SC 研究报告。"""
from __future__ import annotations

import json
import pandas as pd
from pathlib import Path
from typing import Any
from aiask_quant_core.runtime_paths import project_path

from .metrics import _safe_float, _safe_int
from .models import StrategyResult


def _markdown_table(rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> str:
    if not rows:
        return "_No rows._"
    header = "| " + " | ".join(label for label, _ in columns) + " |"
    divider = "| " + " | ".join("---" for _ in columns) + " |"
    body_lines = []
    for row in rows:
        body_lines.append(
            "| "
            + " | ".join(str(row.get(key, "")) for _, key in columns)
            + " |"
        )
    return "\n".join([header, divider, *body_lines])


def _ensure_output_dir(output_dir: Path) -> Path:
    output_dir = project_path(output_dir, name="calendar research output")
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


class CalendarReports:
    def _write_ranking_report(
        self, output_dir, trend_result, spread_result, top_rankings, research_context, llm_bundle,
    ) -> Path:
        trend_summary = dict(trend_result.summary)
        spread_summary = dict(spread_result.summary)
        screen_pass_counts = {
            family: sum(
                1
                for item in items
                if _safe_float((item.get("backtest") or {}).get("summary", {}).get("annualized_return")) >= 0.10
                and _safe_int((item.get("backtest") or {}).get("summary", {}).get("trade_count")) >= 6
            )
            for family, items in top_rankings.items()
        }
        ranking_rows = []
        for family, items in top_rankings.items():
            for rank, item in enumerate(items[:5], start=1):
                summary = dict(item["backtest"]["summary"] or {})
                ranking_rows.append(
                    {
                        "family": family,
                        "rank": rank,
                        "strategy_code": item["config"].strategy_code,
                        "annualized_return": f"{_safe_float(summary.get('annualized_return')):.2%}",
                        "post_cost_sharpe": f"{_safe_float(summary.get('post_cost_sharpe')):.2f}",
                        "max_drawdown": f"{_safe_float(summary.get('max_drawdown')):.2%}",
                        "trade_count": _safe_int(summary.get("trade_count")),
                        "alpha_decay": f"{_safe_float(summary.get('alpha_decay')):.2f}",
                    }
                )
        ranking_table = _markdown_table(
            ranking_rows,
            [
                ("Family", "family"),
                ("Rank", "rank"),
                ("Code", "strategy_code"),
                ("Ann.Return", "annualized_return"),
                ("Post Sharpe", "post_cost_sharpe"),
                ("Max DD", "max_drawdown"),
                ("Trades", "trade_count"),
                ("Alpha Decay", "alpha_decay"),
            ],
        )
        full_report_md = "\n".join(
            [
                "# SC 原油跨月价差全量回测报告",
                "",
                f"- 数据源：`{self.data_path}`",
                "- 窗口：2018-07-26 至 2025-02-19",
                "- regime 口径：`spread_1_2 > 0 -> backwardation`，其余归入 `contango_or_flat`。",
                "- 交割保护：front roll 前 3 日禁止持仓。",
                "",
                "## 候选排序",
                ranking_table,
                "",
                "## 门槛筛选",
                f"- 趋势策略通过 `annualized_return>10% & trade_count>=6` 的候选数：{screen_pass_counts.get('trend', 0)}",
                f"- 套利策略通过 `annualized_return>10% & trade_count>=6` 的候选数：{screen_pass_counts.get('spread', 0)}",
                "- 若某一策略族无达标候选，本报告保留保守成本/容量假设下的最优备选，不强行把未达标结果包装成通过门槛。",
                "",
                "## 趋势策略冠军",
                f"- 名称：`{trend_result.name}`",
                f"- 年化：{_safe_float(trend_summary.get('annualized_return')):.2%}",
                f"- Post-cost Sharpe：{_safe_float(trend_summary.get('post_cost_sharpe')):.2f}",
                f"- 最大回撤：{_safe_float(trend_summary.get('max_drawdown')):.2%}",
                f"- 交易数：{_safe_int(trend_summary.get('trade_count'))}",
                "",
                "## 套利策略冠军",
                f"- 名称：`{spread_result.name}`",
                f"- 年化：{_safe_float(spread_summary.get('annualized_return')):.2%}",
                f"- Post-cost Sharpe：{_safe_float(spread_summary.get('post_cost_sharpe')):.2f}",
                f"- 最大回撤：{_safe_float(spread_summary.get('max_drawdown')):.2%}",
                f"- 交易数：{_safe_int(spread_summary.get('trade_count'))}",
                "",
                "## 研究上下文",
                f"- research_context blocks：{', '.join(research_context.keys())}",
                f"- LLM enrichment status：`{llm_bundle.get('status')}`",
                f"- LLM note：{llm_bundle.get('reason') or 'provider returned optimized candidates.'}",
                "",
            ]
        )
        full_report_path = project_path(output_dir / "sc_full_backtest_report.md")
        full_report_path.write_text(full_report_md, encoding="utf-8")
        return full_report_path

    def _write_reports(
        self,
        *,
        output_dir: Path,
        trend_result: StrategyResult,
        spread_result: StrategyResult,
        top_rankings: dict[str, list[dict[str, Any]]],
        research_context: dict[str, Any],
        llm_bundle: dict[str, Any],
        generalization_report: dict[str, Any],
    ) -> dict[str, str]:
        output_dir = _ensure_output_dir(output_dir)
        full_report_path = self._write_ranking_report(
            output_dir, trend_result, spread_result, top_rankings, research_context, llm_bundle,
        )
        stress_rows = []
        for strategy_label, result in (("trend", trend_result), ("spread", spread_result)):
            for item in result.capacity_panel:
                stress_rows.append({"strategy": strategy_label, **item})
        stress_frame = pd.DataFrame(stress_rows)
        stress_csv_path = project_path(output_dir / "sc_capacity_stress_matrix.csv")
        stress_frame.to_csv(stress_csv_path, index=False)
        stress_md_path = project_path(output_dir / "sc_capacity_stress_matrix.md")
        stress_md_path.write_text(
            "# SC 五档资金压力测试\n\n"
            + _markdown_table(
                stress_rows,
                [
                    ("Strategy", "strategy"),
                    ("Capital", "capital"),
                    ("Ann.Return", "annualized_return"),
                    ("Post Sharpe", "post_cost_sharpe"),
                    ("Max DD", "max_drawdown"),
                    ("Trades", "trade_count"),
                    ("Cap", "capacity_limit_contracts"),
                    ("Bind", "binding_constraint"),
                ],
            )
            + "\n",
            encoding="utf-8",
        )

        candidate_bundle = {
            "llm_status": llm_bundle.get("status"),
            "llm_reason": llm_bundle.get("reason"),
            "baseline_candidates": [trend_result.candidate, spread_result.candidate],
            "optimized_candidates": list(llm_bundle.get("candidates") or []),
            "compiled_dsl": {
                trend_result.strategy_code: trend_result.compiled_dsl,
                spread_result.strategy_code: spread_result.compiled_dsl,
            },
            "research_context": research_context,
        }
        candidate_json_path = project_path(output_dir / "sc_ai_candidate_bundle.json")
        candidate_json_path.write_text(
            json.dumps(candidate_bundle, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        candidate_md_path = project_path(output_dir / "sc_ai_candidate_bundle.md")
        candidate_md_path.write_text(
            "\n".join(
                [
                    "# SC AI Candidate Bundle",
                    "",
                    f"- LLM status: `{llm_bundle.get('status')}`",
                    f"- LLM note: {llm_bundle.get('reason') or 'provider returned optimized candidates.'}",
                    "",
                    "## Baseline Candidates",
                    f"- `{trend_result.name}` -> `{trend_result.strategy_code}`",
                    f"- `{spread_result.name}` -> `{spread_result.strategy_code}`",
                    "",
                    "## Research Context Blocks",
                    f"- {', '.join(research_context.keys())}",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        generalization_md_path = project_path(output_dir / "cross_asset_candidate_validation.md")
        generalization_md_path.write_text(
            "# 跨品种候选验证报告\n\n"
            + _markdown_table(
                list(generalization_report.get("rows") or []),
                [
                    ("Underlying", "underlying"),
                    ("Name", "name"),
                    ("Mode", "validation_mode"),
                    ("History", "history_available"),
                    ("Fee", "fee_available"),
                    ("Notes", "notes"),
                ],
            )
            + "\n",
            encoding="utf-8",
        )

        research_payload_path = project_path(output_dir / "sc_research_context_payload.json")
        research_payload_path.write_text(
            json.dumps(research_context, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        return {
            "full_backtest_report_md": str(full_report_path),
            "capacity_stress_csv": str(stress_csv_path),
            "capacity_stress_md": str(stress_md_path),
            "candidate_bundle_json": str(candidate_json_path),
            "candidate_bundle_md": str(candidate_md_path),
            "cross_asset_validation_md": str(generalization_md_path),
            "research_context_json": str(research_payload_path),
        }

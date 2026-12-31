"""孵化工厂 · 前向收益验证模块。

负责验证策略信号的前向收益，计算真实命中率。
"""

from __future__ import annotations

import logging
import math
import os
from datetime import date, datetime, timezone
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

# 前向验证的时间窗口（交易日）。默认 [5,10,20]（零变化）；
# P2-2：可经 STRATEGY_FACTORY_FORWARD_HORIZONS 覆盖（如 "5,10,20,40" 纳入长线窗口）。
def _resolve_forward_horizons() -> list[int]:
    raw = os.getenv("STRATEGY_FACTORY_FORWARD_HORIZONS")
    if not raw:
        return [5, 10, 20]
    out: list[int] = []
    for tok in str(raw).split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            val = int(tok)
        except ValueError as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation_factory/forward_verifier.py:32: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
        if val > 0 and val not in out:
            out.append(val)
    return out or [5, 10, 20]


FORWARD_HORIZONS = _resolve_forward_horizons()

# === INVERT-DESIGN P1 改动D：市场状态（regime）标签维度 ===
# 每条信号 evidence 可携带三类 regime 标签，verify 据此分组聚合命中率，
# 破除 regime-blind（120 天平均）这宗原罪。标签缺失时归入 "unknown"。
REGIME_DIMENSIONS: tuple[str, ...] = ("trend_regime", "vol_regime", "sentiment_regime")
_NEUTRAL_DIRECTIONS = frozenset({"neutral", "flat", "hold", "0"})
_REGIME_UNKNOWN = "unknown"


def _finite_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as _swallowed:
        logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation_factory/forward_verifier.py:53: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        return None
    return numeric if math.isfinite(numeric) else None

# 孵化周期配置：不同策略类型有不同的孵化特性
INCUBATION_PROFILES: dict[str, dict[str, Any]] = {
    "high_frequency": {
        "families": [
            "momentum", "ma_cross", "mean_reversion_short", "gap_fill",
        ],
        "min_days": 20,
        "min_trades": 30,
        "primary_horizon": 5,
        "secondary_horizon": 10,
    },
    "medium_frequency": {
        "families": [
            "rsi", "volatility_breakout", "event_structure_breakout",
            "north_capital_track", "margin_divergence",
        ],
        "min_days": 30,
        "min_trades": 20,
        "primary_horizon": 10,
        "secondary_horizon": 20,
    },
    "low_frequency": {
        "families": [
            "value_factor", "quality_factor", "growth_factor",
            "multi_factor", "macro_timing", "sector_rotation",
        ],
        "min_days": 45,
        "min_trades": 12,
        "primary_horizon": 20,
        "secondary_horizon": 40,
    },
}


def resolve_incubation_profile(strategy_type: Optional[str]) -> dict[str, Any]:
    """根据策略类型解析孵化配置。"""
    normalized = str(strategy_type or "").strip().lower()
    for profile_name, profile in INCUBATION_PROFILES.items():
        if normalized in profile["families"]:
            return {**profile, "profile_name": profile_name}
    # 默认使用中频配置
    return {**INCUBATION_PROFILES["medium_frequency"], "profile_name": "medium_frequency"}


class ForwardVerifier:
    """前向收益验证器。

    验证策略历史信号在真实市场中的前向收益表现，
    计算无偏的命中率和技能指标。
    """

    async def verify(self, db: Any, strategy: dict[str, Any]) -> dict[str, Any]:
        """
        验证策略的前向收益。

        流程：
        1. 获取策略的历史信号
        2. 对每个信号计算 T+5, T+10, T+20 的前向收益
        3. 计算命中率和技能指标
        4. 返回验证结果
        """
        sid = str(strategy.get("id") or "").strip()
        strategy_type = str(strategy.get("strategy_type") or "").strip()
        profile = resolve_incubation_profile(strategy_type)

        # 获取信号证据
        evidence_list = await self._load_signal_evidence(db, sid)
        def evidence_time(item: dict[str, Any]) -> datetime:
            raw = self._evidence_value(item, "signal_ts") or self._evidence_value(item, "signal_date")
            try:
                parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
            except (TypeError, ValueError):
                return datetime.min.replace(tzinfo=timezone.utc)
        evidence_list = sorted(evidence_list, key=evidence_time)
        if not evidence_list:
            stats_result = await self._verification_from_signal_stats(db, sid, profile)
            return stats_result or self._empty_result(sid, profile)

        # 计算前向收益命中率
        primary_horizon = profile["primary_horizon"]
        secondary_horizon = profile["secondary_horizon"]

        primary_hits = []
        secondary_hits = []
        all_returns: list[float] = []
        primary_directions: list[float] = []
        primary_raw_returns: list[float] = []
        # P6-11: row count is not the statistical unit. Multiple signals emitted
        # on one decision day share market information, so keep the row-level
        # metrics for audit while calculating uncertainty from daily clusters.
        primary_observations: list[dict[str, Any]] = []
        secondary_observations: list[dict[str, Any]] = []
        # 改动D：按 regime 维度分桶收集主窗口命中
        regime_hits: dict[str, dict[str, list[dict[str, Any]]]] = {
            dimension: {} for dimension in REGIME_DIMENSIONS
        }

        # A neutral signal takes no side, so it can neither hit nor miss.  It
        # used to fall through float('neutral') to the long default and was
        # scored as a long bet; now it is excluded and counted.
        excluded_directions = {"neutral": 0, "unrecognized": 0}
        for evidence in evidence_list:
            forward_returns = self._resolve_forward_returns(evidence)
            direction = self._normalize_direction(self._evidence_value(evidence, "direction"))
            if direction == 0:
                raw = str(self._evidence_value(evidence, "direction") or "").strip().lower()
                excluded_directions["neutral" if raw in _NEUTRAL_DIRECTIONS else "unrecognized"] += 1
                continue
            regime_labels = self._resolve_regime_labels(evidence)

            # 主时间窗口
            primary_return = self._extract_forward_return(
                forward_returns, primary_horizon
            )
            if primary_return is not None:
                hit = (primary_return > 0 and direction > 0) or (
                    primary_return < 0 and direction < 0
                )
                hit_value = 1.0 if hit else 0.0
                primary_hits.append(hit_value)
                primary_directions.append(float(direction))
                primary_raw_returns.append(float(primary_return))
                primary_observations.append({
                    "day": self._decision_day(evidence),
                    "event": self._event_cluster(evidence),
                    "code": str(self._evidence_value(evidence, "code") or self._evidence_value(evidence, "symbol") or "").strip(),
                    "direction": int(direction),
                    "hit": hit_value,
                    "directional_return": float(primary_return) * float(direction),
                })
                all_returns.append(float(primary_return) * float(direction))
                for dimension in REGIME_DIMENSIONS:
                    label = regime_labels.get(dimension) or _REGIME_UNKNOWN
                    regime_hits[dimension].setdefault(label, []).append(primary_observations[-1])

            # 次时间窗口
            secondary_return = self._extract_forward_return(
                forward_returns, secondary_horizon
            )
            if secondary_return is not None:
                hit = (secondary_return > 0 and direction > 0) or (
                    secondary_return < 0 and direction < 0
                )
                hit_value = 1.0 if hit else 0.0
                secondary_hits.append(hit_value)
                secondary_observations.append({
                    "day": self._decision_day(evidence),
                    "event": self._event_cluster(evidence),
                    "hit": hit_value,
                })

        # 计算统计指标
        primary_n = len(primary_hits)
        secondary_n = len(secondary_hits)

        primary_hit_rate = float(np.mean(primary_hits)) if primary_hits else 0.0
        secondary_hit_rate = float(np.mean(secondary_hits)) if secondary_hits else 0.0

        independent_days = {row["day"] for row in primary_observations if row["day"]}
        event_clusters = {row["event"] for row in primary_observations if row["event"]}
        # A decision date is the conservative fallback cluster when upstream
        # evidence does not identify an event. One vote per date prevents a
        # burst of duplicate signals from narrowing the confidence interval.
        daily: dict[str, list[dict[str, Any]]] = {}
        for row in primary_observations:
            cluster_key = row["event"] or row["day"] or "unknown"
            daily.setdefault(cluster_key, []).append(row)
        daily_hits = [float(np.mean([row["hit"] for row in rows])) for rows in daily.values()]
        daily_returns = [float(np.mean([row["directional_return"] for row in rows])) for rows in daily.values()]
        dependency_adjusted_lcb = self._compute_skill_lcb(daily_hits, clustered=True)
        primary_skill_lcb = dependency_adjusted_lcb
        secondary_daily = self._cluster_values(secondary_observations)
        secondary_skill_lcb = self._compute_skill_lcb(secondary_daily, clustered=True)
        duplicate_keys = {(row["day"], row["code"], row["direction"]) for row in primary_observations if row["day"] and row["code"]}
        overlap_count = self._count_overlapping_horizons(primary_observations, primary_horizon)

        # 近期表现（最近 20 个信号）
        recent_primary_hits = primary_hits[-20:] if len(primary_hits) > 20 else primary_hits
        recent_primary_hit_rate = float(np.mean(recent_primary_hits)) if recent_primary_hits else 0.0
        recent_primary_skill_lcb = self._compute_skill_lcb(
            self._cluster_values(primary_observations[-20:]), clustered=True
        )

        # 稳定性缺口
        stability_gap = self._compute_stability_gap(primary_hits)

        # 覆盖率
        coverage_ratio = self._compute_coverage_ratio(evidence_list, profile)

        # 前向 Sharpe
        forward_sharpe = self._compute_forward_sharpe(all_returns, primary_horizon)
        forward_ic = self._compute_forward_ic(primary_directions, primary_raw_returns)

        # 改动D：分 regime 命中率聚合（破 regime-blind）
        hit_rate_by_regime = self._aggregate_hit_rate_by_regime(regime_hits)

        result = {
            "strategy_id": sid,
            "profile": profile["profile_name"],
            "primary_horizon": primary_horizon,
            "secondary_horizon": secondary_horizon,
            "primary_effective_n": primary_n,
            "excluded_directions": excluded_directions,
            "hit_rate_by_regime": hit_rate_by_regime,
            "secondary_effective_n": secondary_n,
            "primary_hit_rate": round(primary_hit_rate, 4),
            "secondary_hit_rate": round(secondary_hit_rate, 4),
            "recent_primary_hit_rate": round(recent_primary_hit_rate, 4),
            "primary_skill_lcb": round(primary_skill_lcb, 4),
            "dependency_adjusted_skill_lcb": round(dependency_adjusted_lcb, 4),
            "secondary_skill_lcb": round(secondary_skill_lcb, 4),
            "recent_primary_skill_lcb": round(recent_primary_skill_lcb, 4),
            "stability_gap": round(stability_gap, 4),
            "coverage_ratio": round(coverage_ratio, 4),
            "forward_ic": round(forward_ic, 4),
            "forward_sharpe": round(forward_sharpe, 4),
            "total_signals": len(evidence_list),
            "sample_rows": primary_n,
            "independent_decision_days": len(independent_days),
            "event_clusters": len(event_clusters),
            "repeated_symbol_direction_rows": max(0, primary_n - len(duplicate_keys)),
            "overlapping_holding_period_rows": overlap_count,
            "dependency_adjusted_effective_n": len(daily_hits),
            "mean_directional_return_before_costs": round(float(np.mean([row["directional_return"] for row in primary_observations])) if primary_observations else 0.0, 6),
            "daily_cluster_mean_directional_return_before_costs": round(float(np.mean(daily_returns)) if daily_returns else 0.0, 6),
            "net_return_after_costs": None,
            "cost_adjustment_status": "unknown_cost_inputs",
            "inference_method": "one-vote-per-event-or-decision-day-wilson-lcb-v1",
            "min_days_remaining": max(
                0, profile["min_days"] - len(evidence_list)
            ),
            "min_trades_remaining": max(
                0, profile["min_trades"] - primary_n
            ),
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        if primary_n <= 0:
            stats_result = await self._verification_from_signal_stats(db, sid, profile)
            if stats_result and int(stats_result.get("primary_effective_n") or 0) > 0:
                return stats_result
        return result

    def _decision_day(self, evidence: dict[str, Any]) -> str | None:
        raw = self._evidence_value(evidence, "signal_date") or self._evidence_value(evidence, "signal_ts")
        if raw is None:
            return None
        try:
            return date.fromisoformat(str(raw)[:10]).isoformat()
        except (TypeError, ValueError):
            return None

    def _event_cluster(self, evidence: dict[str, Any]) -> str | None:
        for key in ("event_cluster_id", "event_id", "market_event_id", "source_event_id"):
            raw = self._evidence_value(evidence, key)
            if raw is not None and str(raw).strip():
                return str(raw).strip()
        return None

    def _count_overlapping_horizons(self, observations: list[dict[str, Any]], horizon: int) -> int:
        by_code: dict[str, list[str]] = {}
        for row in observations:
            if row["code"] and row["day"]:
                by_code.setdefault(row["code"], []).append(row["day"])
        overlaps = 0
        for days in by_code.values():
            ordered = sorted(days)
            for previous, current in zip(ordered, ordered[1:]):
                try:
                    if (date.fromisoformat(current) - date.fromisoformat(previous)).days < int(horizon):
                        overlaps += 1
                except ValueError:
                    continue
        return overlaps

    def _cluster_values(self, observations: list[dict[str, Any]]) -> list[float]:
        clusters: dict[str, list[float]] = {}
        for row in observations:
            cluster_key = row.get("event") or row.get("day") or "unknown"
            clusters.setdefault(str(cluster_key), []).append(float(row["hit"]))
        return [float(np.mean(values)) for values in clusters.values()]

    async def _load_signal_evidence(
        self, db: Any, strategy_id: str
    ) -> list[dict[str, Any]]:
        """加载策略的信号证据。"""
        if hasattr(db, "list_strategy_signal_evidence"):
            try:
                return await db.list_strategy_signal_evidence(
                    strategy_id=strategy_id, limit=500
                )
            except Exception as exc:
                logger.warning(
                    "ForwardVerifier: load evidence failed for %s: %s",
                    strategy_id,
                    exc,
                )
        return []

    async def _verification_from_signal_stats(
        self,
        db: Any,
        strategy_id: str,
        profile: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        getter = getattr(db, "get_signal_stats", None)
        if not callable(getter):
            return None
        try:
            signal_stats = await getter(strategy_id)
        except Exception as exc:
            logger.warning("ForwardVerifier: load signal stats failed for %s: %s", strategy_id, exc)
            return None
        if not signal_stats:
            return None
        try:
            from ..strategy_lifecycle_shared import derive_signal_quality

            quality = derive_signal_quality(dict(signal_stats or {}))
        except Exception as exc:
            logger.warning("ForwardVerifier: derive signal stats failed for %s: %s", strategy_id, exc)
            return None
        primary_horizon = int(quality.get("primary_horizon") or profile.get("primary_horizon") or 5)
        secondary_horizon = int(quality.get("secondary_horizon") or profile.get("secondary_horizon") or 10)
        primary_n = int(quality.get("primary_effective_n") or 0)
        secondary_n = int(quality.get("secondary_effective_n") or 0)
        return {
            "strategy_id": strategy_id,
            "profile": profile["profile_name"],
            "primary_horizon": primary_horizon,
            "secondary_horizon": secondary_horizon,
            "primary_effective_n": primary_n,
            "hit_rate_by_regime": dict(signal_stats.get("hit_rate_by_regime") or {}),
            "secondary_effective_n": secondary_n,
            "primary_hit_rate": round(float(quality.get("primary_hit_rate") or 0.0), 4),
            "secondary_hit_rate": round(float(quality.get("secondary_hit_rate") or 0.0), 4),
            "recent_primary_hit_rate": round(float(quality.get("recent_primary_hit_rate") or 0.0), 4),
            "primary_skill_lcb": round(float(quality.get("primary_skill_lcb") or 0.0), 4),
            "secondary_skill_lcb": round(float(quality.get("secondary_skill_lcb") or 0.0), 4),
            "recent_primary_skill_lcb": round(float(quality.get("recent_primary_skill_lcb") or 0.0), 4),
            "stability_gap": round(float(quality.get("stability_gap") or 0.0), 4),
            "coverage_ratio": round(float(quality.get("coverage_ratio") or 0.0), 4),
            "forward_ic": round(float(quality.get("primary_forward_ic") or quality.get("forward_ic") or 0.0), 4),
            "forward_sharpe": round(float(quality.get("primary_forward_sharpe") or quality.get("forward_sharpe") or 0.0), 4),
            "total_signals": int(signal_stats.get("raw_signal_count") or signal_stats.get("total_signals") or 0),
            "min_days_remaining": max(0, int(profile["min_days"]) - primary_n),
            "min_trades_remaining": max(0, int(profile["min_trades"]) - primary_n),
            "source": "signal_stats",
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }

    def _evidence_payload(self, evidence: dict[str, Any]) -> dict[str, Any]:
        payload = dict(evidence or {})
        nested = payload.get("payload")
        if isinstance(nested, dict):
            return nested
        nested = payload.get("evidence_payload")
        return dict(nested or {}) if isinstance(nested, dict) else {}

    def _evidence_value(self, evidence: dict[str, Any], key: str) -> Any:
        payload = dict(evidence or {})
        if payload.get(key) is not None:
            return payload.get(key)
        return self._evidence_payload(payload).get(key)

    def _resolve_forward_returns(self, evidence: dict[str, Any]) -> dict[str, Any]:
        payload = dict(evidence or {})
        raw = payload.get("forward_returns")
        if raw in (None, "", {}):
            raw = self._evidence_payload(payload).get("forward_returns")
        return dict(raw or {}) if isinstance(raw, dict) else {}

    def _normalize_direction(self, direction: Any) -> int:
        """标准化信号方向：1 多 / -1 空 / 0 不参与命中统计（中性或无法识别）。

        缺失方向沿用历史默认（做多）。
        """
        if direction is None:
            return 1
        text = str(direction).strip().lower()
        if text in ("up", "long", "buy", "1"):
            return 1
        if text in ("down", "short", "sell", "-1"):
            return -1
        if text in _NEUTRAL_DIRECTIONS:
            return 0
        try:
            numeric = float(text)
        except ValueError:
            return 0
        if not math.isfinite(numeric) or numeric == 0:
            return 0
        return 1 if numeric > 0 else -1

    def _resolve_regime_labels(self, evidence: dict[str, Any]) -> dict[str, str]:
        """改动D：从一条 evidence 解析市场状态标签。

        标签来源优先级：evidence 顶层字段 → evidence_payload 内嵌 → regime 子字典。
        任一维度缺失时归入 "unknown"，保证聚合永不丢信号。
        """
        payload = dict(evidence or {})
        nested = {
            **self._evidence_payload(payload),
            **dict(payload.get("evidence_payload") or {}),
        }
        regime_block = dict(payload.get("regime") or nested.get("regime") or {})
        labels: dict[str, str] = {}
        for dimension in REGIME_DIMENSIONS:
            raw = (
                payload.get(dimension)
                if payload.get(dimension) is not None
                else nested.get(dimension)
                if nested.get(dimension) is not None
                else regime_block.get(dimension)
            )
            label = str(raw or "").strip().lower()
            labels[dimension] = label or _REGIME_UNKNOWN
        return labels

    def _aggregate_hit_rate_by_regime(
        self, regime_hits: dict[str, dict[str, list[dict[str, Any]]]]
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """改动D：按每个 regime 维度的每个标签聚合命中率 + skill_lcb + n。

        晋升门（改动B/P3）将要求"跨主要 regime 都有正 skill"，本结构是其输入。
        """
        result: dict[str, dict[str, dict[str, Any]]] = {}
        for dimension in REGIME_DIMENSIONS:
            buckets = regime_hits.get(dimension) or {}
            dimension_summary: dict[str, dict[str, Any]] = {}
            for label, observations in buckets.items():
                hits = self._cluster_values(observations)
                if not hits:
                    continue
                hit_rate = float(np.mean(hits))
                dimension_summary[label] = {
                    "hit_rate": round(hit_rate, 4),
                    "skill_lcb": round(self._compute_skill_lcb(hits, clustered=True), 4),
                    "n": len(hits),
                }
            result[dimension] = dimension_summary
        return result

    def _extract_forward_return(
        self, forward_returns: dict[str, Any], horizon: int
    ) -> Optional[float]:
        """提取指定时间窗口的前向收益。"""
        for key in (
            f"forward_{horizon}d",
            f"return_{horizon}d",
            f"fwd_{horizon}",
            f"{horizon}d",
            str(horizon),
        ):
            value = forward_returns.get(key)
            if value is not None:
                numeric = _finite_float(value)
                if numeric is not None:
                    return numeric
        return None

    def _compute_skill_lcb(self, hits: list[float], *, clustered: bool = False) -> float:
        """
        计算技能下界（Skill Lower Confidence Bound）。

        Wilson lower bound of hit probability, minus the random baseline 0.5.
        """
        if not clustered or len(hits) < 5:
            return 0.0
        arr = np.array([hit for hit in hits if _finite_float(hit) is not None], dtype=np.float64)
        if len(arr) < 5:
            return 0.0
        hit_rate = float(np.mean(arr))
        n = len(arr)
        z = 1.96
        denominator = 1.0 + z * z / n
        center = (hit_rate + z * z / (2.0 * n)) / denominator
        margin = z * np.sqrt(
            (hit_rate * (1.0 - hit_rate) + z * z / (4.0 * n)) / n
        ) / denominator
        return float(center - margin - 0.5)

    def _compute_stability_gap(self, hits: list[float]) -> float:
        """
        计算稳定性缺口。

        stability_gap = |recent_hit_rate - overall_hit_rate|
        近期定义为最近 1/3 的样本。
        """
        if len(hits) < 10:
            return 0.0
        arr = np.array([hit for hit in hits if _finite_float(hit) is not None], dtype=np.float64)
        if len(arr) < 10:
            return 0.0
        overall = float(np.mean(arr))
        split_point = max(5, len(arr) // 3)
        recent = float(np.mean(arr[-split_point:]))
        return abs(recent - overall)

    def _compute_coverage_ratio(
        self, evidence_list: list[dict[str, Any]], profile: dict[str, Any]
    ) -> float:
        """
        计算信号覆盖率。

        coverage = 有前向收益的信号数 / 总信号数
        """
        if not evidence_list:
            return 0.0
        total = len(evidence_list)
        horizons = {
            profile.get("primary_horizon"),
            profile.get("secondary_horizon"),
            *FORWARD_HORIZONS,
        }
        with_returns = sum(
            1
            for e in evidence_list
            if any(
                self._extract_forward_return(self._resolve_forward_returns(e), int(horizon)) is not None
                for horizon in horizons
                if _finite_float(horizon) is not None and int(float(horizon)) > 0
            )
        )
        return with_returns / total if total > 0 else 0.0

    def _compute_forward_ic(
        self,
        directions: list[float],
        returns: list[float],
    ) -> float:
        """Compute signal-direction IC with directional mean fallback."""
        if len(directions) < 5 or len(returns) < 5:
            return 0.0
        pairs = [
            (direction, ret)
            for direction, ret in zip(directions, returns)
            if _finite_float(direction) is not None and _finite_float(ret) is not None
        ]
        if len(pairs) < 5:
            return 0.0
        dir_arr = np.array([item[0] for item in pairs], dtype=np.float64)
        ret_arr = np.array([item[1] for item in pairs], dtype=np.float64)
        if float(np.std(dir_arr)) > 1e-10 and float(np.std(ret_arr)) > 1e-10:
            corr = float(np.corrcoef(dir_arr, ret_arr)[0, 1])
            if np.isfinite(corr):
                return corr
        fallback = float(np.mean(dir_arr * ret_arr))
        return fallback if math.isfinite(fallback) else 0.0

    def _compute_forward_sharpe(self, returns: list[float], horizon_days: int = 1) -> float:
        """计算前向 Sharpe ratio。"""
        if len(returns) < 5:
            return 0.0
        arr = np.array([ret for ret in returns if _finite_float(ret) is not None], dtype=np.float64)
        if len(arr) < 5:
            return 0.0
        mean_return = float(np.mean(arr))
        std_return = float(np.std(arr, ddof=1))
        if not math.isfinite(mean_return) or not math.isfinite(std_return) or std_return < 1e-10:
            return 0.0
        annualization = np.sqrt(252.0 / max(1, int(horizon_days or 1)))
        result = float(mean_return / std_return * annualization)
        return result if math.isfinite(result) else 0.0

    def _empty_result(self, strategy_id: str, profile: dict[str, Any]) -> dict[str, Any]:
        """无信号时的空结果。"""
        return {
            "strategy_id": strategy_id,
            "profile": profile["profile_name"],
            "primary_horizon": profile["primary_horizon"],
            "secondary_horizon": profile["secondary_horizon"],
            "primary_effective_n": 0,
            "secondary_effective_n": 0,
            "primary_hit_rate": 0.0,
            "secondary_hit_rate": 0.0,
            "recent_primary_hit_rate": 0.0,
            "primary_skill_lcb": 0.0,
            "secondary_skill_lcb": 0.0,
            "recent_primary_skill_lcb": 0.0,
            "stability_gap": 0.0,
            "coverage_ratio": 0.0,
            "forward_ic": 0.0,
            "forward_sharpe": 0.0,
            "hit_rate_by_regime": {dimension: {} for dimension in REGIME_DIMENSIONS},
            "total_signals": 0,
            "min_days_remaining": profile["min_days"],
            "min_trades_remaining": profile["min_trades"],
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }

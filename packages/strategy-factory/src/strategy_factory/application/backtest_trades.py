"""Closed round trips, trade distributions and sample density."""
from __future__ import annotations

from typing import Any, List, Optional

import numpy as np


class TradeProfileMetrics:
    @staticmethod
    def _trade_density_observation_days(
        *,
        metrics: dict[str, Any],
        target_metrics: dict[str, Any],
        combined_metrics: dict[str, Any],
        event_window_metrics: dict[str, Any],
        lookback_days: float,
        post_days: float,
        trade_count: float,
        avg_holding_days: float,
    ) -> float:
        candidates: list[float] = [max(1.0, lookback_days + post_days)]
        for payload in (metrics, target_metrics, combined_metrics):
            curve_points = float(payload.get("portfolio_curve_points") or payload.get("curve_points") or 0.0)
            if curve_points > 0:
                candidates.append(curve_points)
        event_sample_days = float(event_window_metrics.get("estimation_days_used") or 0.0) + float(
            event_window_metrics.get("post_days_used") or 0.0
        )
        if event_sample_days > 0:
            candidates.append(event_sample_days)
        if trade_count > 0 and avg_holding_days > 0:
            candidates.append(float(lookback_days) + float(trade_count) * float(avg_holding_days))
        return max(1.0, *candidates)
    @staticmethod
    def _finite_float(value: Any, default: float = 0.0) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return float(default)
        if not np.isfinite(result):
            return float(default)
        return float(result)

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float:
        if not values:
            return 0.0
        arr = np.asarray(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if arr.size <= 0:
            return 0.0
        return float(np.percentile(arr, percentile))

    @classmethod
    def _trade_profile_from_round_trips(
        cls,
        round_trips: Any,
        *,
        initial_capital: float = 100000.0,
    ) -> dict[str, Any]:
        rows = [dict(item or {}) for item in list(round_trips or []) if isinstance(item, dict)]
        closed_rows = [
            item
            for item in rows
            if str(item.get("status") or "").strip().lower() in {"", "closed"}
        ]
        if not closed_rows:
            return {
                "trade_profile_available": False,
                "trade_profile_source": "round_trip_positions",
                "trade_distribution": {
                    "available": False,
                    "source": "round_trip_positions",
                    "sample_count": 0,
                },
            }

        pnl_values = [cls._finite_float(item.get("realized_pnl")) for item in closed_rows]
        return_values = [
            cls._finite_float(item.get("realized_return"))
            for item in closed_rows
            if item.get("realized_return") is not None
        ]
        if not return_values and initial_capital > 0:
            return_values = [pnl / float(initial_capital) for pnl in pnl_values]
        holding_days = [
            cls._finite_float(item.get("hold_days"))
            for item in closed_rows
            if item.get("hold_days") is not None
        ]
        wins = [value for value in pnl_values if value > 0]
        losses = [value for value in pnl_values if value < 0]
        flats = [value for value in pnl_values if value == 0]
        gross_profit = float(sum(wins))
        gross_loss = float(abs(sum(losses)))
        profit_factor = (
            None
            if gross_loss <= 0 and gross_profit > 0
            else (gross_profit / gross_loss if gross_loss > 0 else 0.0)
        )
        expectancy = float(sum(pnl_values) / len(pnl_values)) if pnl_values else 0.0
        expectancy_return = float(sum(return_values) / len(return_values)) if return_values else 0.0
        avg_win = float(sum(wins) / len(wins)) if wins else 0.0
        avg_loss = float(abs(sum(losses) / len(losses))) if losses else 0.0
        payoff_ratio = float(avg_win / avg_loss) if avg_win > 0 and avg_loss > 0 else 0.0
        win_rate = float(len(wins) / len(pnl_values)) if pnl_values else 0.0
        breakeven_win_rate = float(avg_loss / (avg_win + avg_loss)) if (avg_win + avg_loss) > 0 else 0.0
        return {
            "trade_profile_available": True,
            "trade_profile_source": "round_trip_positions",
            "trade_count": int(len(pnl_values)),
            "trades_count": int(len(pnl_values)),
            "closed_round_trip_count": int(len(pnl_values)),
            "win_rate": round(win_rate, 6),
            "profit_factor": None if profit_factor is None else round(profit_factor, 6),
            "expectancy": round(expectancy, 6),
            "expectancy_return": round(expectancy_return, 6),
            "avg_win": round(avg_win, 6),
            "avg_loss": round(avg_loss, 6),
            "payoff_ratio": round(payoff_ratio, 6),
            "breakeven_win_rate": round(breakeven_win_rate, 6),
            "gross_profit": round(gross_profit, 6),
            "gross_loss": round(gross_loss, 6),
            "trade_distribution": {
                "available": True,
                "source": "round_trip_positions",
                "sample_count": int(len(pnl_values)),
                "win_count": int(len(wins)),
                "loss_count": int(len(losses)),
                "flat_count": int(len(flats)),
                "pnl_mean": round(float(np.mean(pnl_values)), 6),
                "pnl_median": round(float(np.median(pnl_values)), 6),
                "pnl_std": round(float(np.std(pnl_values)), 6),
                "pnl_min": round(float(min(pnl_values)), 6),
                "pnl_max": round(float(max(pnl_values)), 6),
                "pnl_p10": round(cls._percentile(pnl_values, 10), 6),
                "pnl_p25": round(cls._percentile(pnl_values, 25), 6),
                "pnl_p75": round(cls._percentile(pnl_values, 75), 6),
                "pnl_p90": round(cls._percentile(pnl_values, 90), 6),
                "return_mean": round(float(np.mean(return_values)), 6) if return_values else 0.0,
                "return_median": round(float(np.median(return_values)), 6) if return_values else 0.0,
                "return_p10": round(cls._percentile(return_values, 10), 6) if return_values else 0.0,
                "return_p90": round(cls._percentile(return_values, 90), 6) if return_values else 0.0,
                "avg_holding_days": round(float(np.mean(holding_days)), 6) if holding_days else 0.0,
                "holding_days_p50": round(cls._percentile(holding_days, 50), 6) if holding_days else 0.0,
                "holding_days_p90": round(cls._percentile(holding_days, 90), 6) if holding_days else 0.0,
            },
        }

    @classmethod
    def _trade_profile_from_trades(
        cls,
        trades: Any,
        *,
        initial_capital: float = 100000.0,
    ) -> dict[str, Any]:
        rows = [dict(item or {}) for item in list(trades or []) if isinstance(item, dict)]
        exit_rows = [
            item
            for item in rows
            if int(cls._finite_float(item.get("signal"), 0.0)) < 0
            or str(item.get("action") or "").strip().lower() in {"exit", "reduce", "sell"}
            or cls._finite_float(item.get("profit"), 0.0) != 0.0
        ]
        if not exit_rows:
            return {
                "trade_profile_available": False,
                "trade_profile_source": "trades",
                "trade_distribution": {
                    "available": False,
                    "source": "trades",
                    "sample_count": 0,
                },
            }
        round_trips = []
        for index, item in enumerate(exit_rows, 1):
            pnl = cls._finite_float(item.get("profit"))
            notional = abs(cls._finite_float(item.get("shares")) * cls._finite_float(item.get("price")))
            round_trips.append(
                {
                    "round_trip_id": f"trade_exit_{index}",
                    "status": "closed",
                    "realized_pnl": pnl,
                    "realized_return": pnl / notional if notional > 0 else (pnl / initial_capital if initial_capital > 0 else 0.0),
                    "hold_days": item.get("holding_days"),
                }
            )
        profile = cls._trade_profile_from_round_trips(round_trips, initial_capital=initial_capital)
        profile["trade_profile_source"] = "trades"
        distribution = dict(profile.get("trade_distribution") or {})
        distribution["source"] = "trades"
        profile["trade_distribution"] = distribution
        return profile

    @classmethod
    def _trade_profile_from_metric(cls, metric: Optional[dict[str, Any]]) -> dict[str, Any]:
        payload = dict(metric or {})
        initial_capital = cls._finite_float(payload.get("initial_capital"), 100000.0)
        profile = cls._trade_profile_from_round_trips(
            payload.get("round_trip_positions"),
            initial_capital=initial_capital,
        )
        if not profile.get("trade_profile_available"):
            profile = cls._trade_profile_from_trades(
                payload.get("trades"),
                initial_capital=initial_capital,
            )
        if profile.get("trade_profile_available"):
            return profile
        return {
            "trade_profile_available": False,
            "trade_profile_source": "unavailable",
            "trade_profile_unavailable_reason": (
                "missing_round_trip_positions_and_trades"
                if not payload.get("round_trip_positions") and not payload.get("trades")
                else "no_closed_trade_pnl"
            ),
            "trade_distribution": dict(profile.get("trade_distribution") or {}),
        }

    @classmethod
    def _merge_trade_profile_metrics(cls, metric: Optional[dict[str, Any]]) -> dict[str, Any]:
        payload = dict(metric or {})
        profile = cls._trade_profile_from_metric(payload)
        for key, value in profile.items():
            if value in (None, "", [], {}):
                continue
            payload[key] = value
        return payload

    @classmethod
    def _aggregate_trade_profile_metrics(
        cls,
        results: List[dict],
        *,
        initial_capital: float = 100000.0,
    ) -> dict[str, Any]:
        round_trips: list[dict[str, Any]] = []
        trades: list[dict[str, Any]] = []
        for metric in list(results or []):
            payload = dict(metric or {})
            for item in list(payload.get("round_trip_positions") or []):
                if isinstance(item, dict):
                    round_trips.append(dict(item))
            if not round_trips:
                for item in list(payload.get("trades") or []):
                    if isinstance(item, dict):
                        trades.append(dict(item))
        profile = cls._trade_profile_from_round_trips(round_trips, initial_capital=initial_capital)
        if not profile.get("trade_profile_available"):
            profile = cls._trade_profile_from_trades(trades, initial_capital=initial_capital)
        if profile.get("trade_profile_available"):
            profile["trade_profile_aggregation"] = "component_closed_trades"
            return profile
        return {
            "trade_profile_available": False,
            "trade_profile_source": "unavailable",
            "trade_profile_unavailable_reason": "no_component_closed_trade_pnl",
            "trade_distribution": dict(profile.get("trade_distribution") or {}),
        }

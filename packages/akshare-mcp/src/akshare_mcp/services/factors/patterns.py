"""Similarity evidence over historical returns."""
import numpy as np

from ..data_pipeline import normalize_klines


def _build_similar_pattern_report(klines: list[dict], window_days: int, top_n: int, forward_days: list[int]) -> dict:
    ordered = normalize_klines(klines)
    closes = np.array([float(k.get("close", 0) or 0) for k in ordered], dtype=np.float64)
    max_forward = max(forward_days) if forward_days else 10
    if len(closes) < window_days * 3 + max_forward:
        return {"matches": [], "aggregate_prediction": {}, "pattern_window": window_days}
    latest_window = closes[-window_days:]
    latest_returns = np.diff(latest_window) / np.maximum(latest_window[:-1], 1e-12)
    latest_start = len(closes) - window_days
    matches = []
    for start in range(20, latest_start - max_forward):
        end = start + window_days
        if end >= latest_start:
            break
        hist_window = closes[start:end]
        hist_returns = np.diff(hist_window) / np.maximum(hist_window[:-1], 1e-12)
        if np.std(hist_returns) < 1e-12 or np.std(latest_returns) < 1e-12:
            similarity = 0.0
        else:
            similarity = float(np.corrcoef(latest_returns, hist_returns)[0, 1])
        if not np.isfinite(similarity):
            continue
        end_idx = end - 1
        future = {}
        for fd in forward_days:
            future_idx = end_idx + int(fd)
            if future_idx >= len(closes) or closes[end_idx] <= 0:
                continue
            future[f"{fd}d"] = round(float((closes[future_idx] - closes[end_idx]) / closes[end_idx]), 4)
        regime_ret = (closes[end_idx] - closes[start]) / closes[start] if closes[start] > 0 else 0.0
        regime = "bullish" if regime_ret >= 0.05 else ("bearish" if regime_ret <= -0.05 else "neutral")
        matches.append({
            "pattern_end_date": ordered[end_idx].get("date") or ordered[end_idx].get("time"),
            "similarity": round(similarity, 4),
            "market_regime": regime,
            "forward_returns": future,
        })
    matches = sorted(matches, key=lambda item: item["similarity"], reverse=True)[:top_n]
    aggregate = {}
    for fd in forward_days:
        values = [item["forward_returns"].get(f"{fd}d") for item in matches if f"{fd}d" in item["forward_returns"]]
        values = [float(v) for v in values if v is not None]
        aggregate[f"{fd}d"] = {
            "samples": len(values),
            "avg_return": round(float(np.mean(values)), 4) if values else None,
            "hit_rate": round(float(np.mean(np.array(values) > 0)), 4) if values else None,
        }
    return {"matches": matches, "aggregate_prediction": aggregate, "pattern_window": window_days}

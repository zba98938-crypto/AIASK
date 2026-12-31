"""Reproducible date-level factor effect package from point-in-time cross sections."""
from __future__ import annotations

import hashlib
import json
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

VERSION = "factor_effect_package.v1"
_REQUIRED = {"date", "security", "factor", "forward_return"}


def _interval(values: list[float], *, seed: int, draws: int = 2000) -> dict[str, float | None]:
    clean = np.asarray([v for v in values if np.isfinite(v)], dtype=float)
    if clean.size == 0:
        return {"lower_95": None, "upper_95": None}
    rng = np.random.default_rng(seed)
    means = np.mean(rng.choice(clean, size=(draws, clean.size), replace=True), axis=1)
    lo, hi = np.quantile(means, [0.025, 0.975])
    return {"lower_95": float(lo), "upper_95": float(hi)}


def build_factor_effect_package(observations: pd.DataFrame, *, candidate_version: str,
        direction: int = 1, benchmark_return_by_date: dict[Any, float] | None = None,
        cost_bps_per_turnover: float = 0.0, min_cross_section: int = 3, groups: int = 5) -> dict[str, Any]:
    """Build separate prediction, exposure, and simple tradable-effect summaries.

    Each input row is one security observation as known at each date. Factor sign
    is applied exactly once here. Returns must use the predeclared forward horizon.
    """
    if not candidate_version or direction not in (-1, 1) or min_cross_section < 3 or groups < 2:
        raise ValueError("factor_effect_contract_invalid")
    if cost_bps_per_turnover < 0 or not np.isfinite(cost_bps_per_turnover):
        raise ValueError("factor_effect_contract_invalid")
    if not isinstance(observations, pd.DataFrame) or not _REQUIRED.issubset(observations.columns):
        raise ValueError("factor_effect_columns_missing")
    frame = observations.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    frame["factor"] = pd.to_numeric(frame["factor"], errors="coerce") * direction
    frame["forward_return"] = pd.to_numeric(frame["forward_return"], errors="coerce")
    if frame["security"].isna().any() or frame.duplicated(["date", "security"]).any():
        raise ValueError("factor_effect_duplicate_or_missing_security")
    if frame["date"].isna().any():
        raise ValueError("factor_effect_invalid_date")
    benchmark = {pd.Timestamp(k).strftime("%Y-%m-%d"): float(v) for k, v in (benchmark_return_by_date or {}).items()}
    per_date: list[dict[str, Any]] = []
    prior_members: dict[int, set[str]] = {}
    for day, raw in frame.groupby("date", sort=True):
        valid = raw[np.isfinite(raw["factor"]) & np.isfinite(raw["forward_return"])].copy()
        n = len(valid)
        row: dict[str, Any] = {"date": day, "observed_n": int(len(raw)), "valid_n": n,
            "coverage": float(n / len(raw)) if len(raw) else 0.0, "eligible": n >= min_cross_section}
        if n >= min_cross_section and valid["factor"].nunique() > 1 and valid["forward_return"].nunique() > 1:
            ic = float(spearmanr(valid["factor"], valid["forward_return"]).statistic)
            row["signed_rank_ic"] = ic if np.isfinite(ic) else None
            row["raw_rank_ic"] = row["signed_rank_ic"] * direction if row["signed_rank_ic"] is not None else None
            valid["bucket"] = pd.qcut(valid["factor"].rank(method="first"), q=min(groups, n), labels=False) + 1
            bucket_means = valid.groupby("bucket", observed=True)["forward_return"].mean()
            for bucket, value in bucket_means.items():
                row[f"group_{int(bucket)}_return"] = float(value)
            row["long_short_return"] = float(bucket_means.iloc[-1] - bucket_means.iloc[0]) if len(bucket_means) > 1 else None
            turnovers = []
            for bucket in range(1, min(groups, n) + 1):
                members = set(valid.loc[valid["bucket"] == bucket, "security"].astype(str))
                previous = prior_members.get(bucket)
                if previous is not None:
                    turnover = float(1 - len(members & previous) / max(len(members | previous), 1))
                    row[f"group_{bucket}_turnover"] = turnover
                    turnovers.append(turnover)
                prior_members[bucket] = members
            row["long_short_turnover"] = float(np.mean(turnovers)) if turnovers else None
            if "industry" in valid:
                shares = valid["industry"].astype("string").value_counts(normalize=True)
                row["industry_max_share"] = float(shares.max()) if len(shares) else None
                row["industry_exposure"] = {str(k): float(v) for k, v in shares.items()}
            if "market_cap" in valid:
                cap = pd.to_numeric(valid["market_cap"], errors="coerce")
                row["size_factor_correlation"] = float(valid["factor"].corr(np.log(cap.where(cap > 0)), method="spearman")) if cap.notna().sum() >= 3 else None
            gross, turnover = row["long_short_return"], row["long_short_turnover"]
            row["cost_return"] = turnover * cost_bps_per_turnover / 10000 if turnover is not None else None
            row["net_return"] = gross - row["cost_return"] if gross is not None and row["cost_return"] is not None else None
            row["benchmark_return"] = benchmark.get(day)
            row["net_increment_vs_benchmark"] = row["net_return"] - row["benchmark_return"] if row["net_return"] is not None and row["benchmark_return"] is not None else None
        else:
            row.update(signed_rank_ic=None, raw_rank_ic=None, long_short_return=None, long_short_turnover=None,
                cost_return=None, net_return=None, benchmark_return=benchmark.get(day), net_increment_vs_benchmark=None)
        per_date.append(row)
    dates = pd.DataFrame(per_date)
    def stats_for(key: str) -> dict[str, Any]:
        values = pd.to_numeric(dates.get(key, pd.Series(dtype=float)), errors="coerce").dropna().to_numpy(float)
        return {"n": int(values.size), "mean": float(values.mean()) if values.size else None,
            "std": float(values.std(ddof=1)) if values.size > 1 else None}
    ic_values = pd.to_numeric(dates["signed_rank_ic"], errors="coerce").dropna().tolist()
    net_values = pd.to_numeric(dates["net_return"], errors="coerce").dropna().tolist()
    inc_values = pd.to_numeric(dates["net_increment_vs_benchmark"], errors="coerce").dropna().tolist()
    contract = {"purpose": "exploratory_long_short", "turnover_model": "membership_overlap", "version": VERSION, "candidate_version": candidate_version, "direction": direction,
        "cost_bps_per_turnover": float(cost_bps_per_turnover), "min_cross_section": min_cross_section, "groups": groups}
    package_id = hashlib.sha256(json.dumps([contract, per_date], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"admission_granted": False, "version": VERSION, "package_id": package_id, "contract": contract,
        "summary": {"raw_rank_ic": stats_for("raw_rank_ic"), "signed_rank_ic": stats_for("signed_rank_ic"),
            "coverage": stats_for("coverage"), "valid_cross_section": stats_for("valid_n"),
            "net_return": stats_for("net_return"), "net_increment_vs_benchmark": stats_for("net_increment_vs_benchmark"),
            "ic_interval": _interval(ic_values, seed=1), "net_return_interval": _interval(net_values, seed=2),
            "benchmark_increment_interval": _interval(inc_values, seed=3)},
        "by_date": per_date, "status": "measured" if ic_values else "unmeasurable"}

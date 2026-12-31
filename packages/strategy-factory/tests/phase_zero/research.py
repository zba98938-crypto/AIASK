"""Isolated interpretation of the historical research document. No admission side effects."""

from math import isfinite
import json


def assess(row):
    def number(v):
        return type(v) in (int, float) and isfinite(v)

    if not all(
        number(row.get(k)) for k in ("h5", "h10", "lcb5", "lcb10", "sharpe", "ic")
    ):
        return "unmeasurable"
    if any(row[k] < 0 or int(row[k]) != row[k] for k in ("h5", "h10")):
        return "unmeasurable"
    if abs(row["ic"]) < 0.015 or row.get("stable") is not True:
        return "unmeasurable"
    windows = row.get("windows")
    if not windows or any(
        not isinstance(w, (tuple, list))
        or len(w) != 3
        or not all(map(number, w))
        or w[0] > w[1]
        for w in windows
    ):
        return "unmeasurable"
    pair = any(a[1] < b[0] and min(a[2], b[2]) > 0 for a in windows for b in windows)
    return (
        "met"
        if pair
        and row["h5"] >= 40
        and row["h10"] >= 25
        and row["lcb5"] >= -0.02
        and min(row["lcb10"], row["sharpe"], row["ic"]) > 0
        else "not_met"
    )


if __name__ == "__main__":
    from akshare_mcp.services.factor_mining_factory import quality as q

    print(
        json.dumps(
            dict(
                active=q.QUALITY_PROFILE_ACTIVE,
                thresholds=q.QUALITY_THRESHOLDS,
                reference="docs/RESEARCH_TRACK_SUCCESS_CRITERIA.md",
                production_verified=False,
            )
        )
    )

"""Shared read-only projections for the source checkout's strategy reports."""

from __future__ import annotations

import json
import sqlite3


# The historical dashboard measures positive five-day returns, not admission.
# An unobserved return cannot contribute a loss or the third usable sample.
SKILL_QUERY = """
    SELECT sig.strategy_id, COUNT(DISTINCT sig.id) AS signal_count,
           AVG(fwd.actual_return > 0) AS hit_rate, AVG(fwd.actual_return) AS avg_return,
           MIN(sig.signal_date) AS first_signal, MAX(sig.signal_date) AS last_signal
    FROM strategy_signals sig
    JOIN signal_forward_returns fwd ON sig.id = fwd.signal_id
    WHERE fwd.forward_days = 5 AND typeof(fwd.actual_return) IN ('integer', 'real')
    GROUP BY sig.strategy_id
    HAVING COUNT(DISTINCT sig.id) >= 3
"""
CONTRACTS = ("compiled_dsl", "evidence_chain", "confidence_contract", "trade_prediction_contract")


def object_fields(raw: object) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, (str, bytes)) else None
    except (ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def percentage(count: int, total: int) -> str:
    return f"{count / total:.1%}" if total else "N/A"


def strategy_rows(db: sqlite3.Connection) -> str:
    """Return a fixed SQL projection. Only a recorded lane or legacy lane is evidence.

    A proposed budget track, the strategy status and the linked account stage
    can all differ from the eventual submission decision.
    """
    columns = {row[1] for row in db.execute("PRAGMA table_info(strategies)")}
    if not columns:
        raise sqlite3.OperationalError("missing table: strategies")
    legacy = "NULLIF(lower(trim(incubating)), '')" if "incubating" in columns else "NULL"
    raw = "CASE WHEN json_valid(params) THEN params END" if "params" in columns else "NULL"
    return f"""
        SELECT *, COALESCE(
            CASE WHEN json_type(valid_params, '$.submission_lane') = 'text'
                 THEN NULLIF(lower(trim(json_extract(valid_params, '$.submission_lane'))), '') END,
            {legacy}, 'unknown'
        ) AS recorded_lane
        FROM (SELECT *, {raw} AS valid_params FROM strategies)
    """


def lane_counts(db: sqlite3.Connection) -> dict[str, int]:
    return dict(
        db.execute(f"""
        SELECT recorded_lane, COUNT(*) FROM ({strategy_rows(db)})
        GROUP BY recorded_lane ORDER BY COUNT(*) DESC, recorded_lane
    """)
    )


def show_lanes(db: sqlite3.Connection) -> None:
    counts = lane_counts(db)
    print("策略提交通道（含旧版记录）")
    for lane in ("observe_incubation", "formal_incubation", "unknown"):
        counts.setdefault(lane, 0)
    for lane, count in counts.items():
        print(f"  {lane}: {count}")
    print(f"总计: {sum(counts.values())}")
    print("通道计数不能证明已通过质量门禁或取得交易资格。")


def show_contract_coverage(db: sqlite3.Connection, *, with_evidence: bool = False) -> None:
    """Report field presence only. Never infer gate outcomes from a field count."""
    fields = ", ".join(f"COUNT(json_extract(valid_params, '$.{name}'))" for name in CONTRACTS)
    linked = (
        "AND EXISTS (SELECT 1 FROM strategy_signal_evidence e WHERE e.strategy_id = s.id)" if with_evidence else ""
    )
    total, *counts = db.execute(f"""
        SELECT COUNT(*), {fields} FROM ({strategy_rows(db)}) AS s
        WHERE recorded_lane = 'observe_incubation' {linked}
    """).fetchone()
    print(f"observe_incubation strategies: {total:,}")
    for key, count in zip(CONTRACTS, counts, strict=True):
        print(f"  {key}: {count:,} ({percentage(count, total)})")


def high_skill_by_lane(db: sqlite3.Connection) -> dict[str, int]:
    return dict(
        db.execute(f"""
        SELECT s.recorded_lane, COUNT(*) FROM ({strategy_rows(db)}) s
        JOIN ({SKILL_QUERY}) skill ON skill.strategy_id = s.id
        WHERE skill.hit_rate >= 0.55 GROUP BY s.recorded_lane ORDER BY COUNT(*) DESC
    """)
    )

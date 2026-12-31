"""PR-F6: 因子有效性自动筛选。

从 factor_ic_history 表自动筛选有效因子，替代 FACTORY_RESEARCH_FACTORS 硬编码。

有效因子标准：
- |Rank IC 均值| > 0.03（任一 horizon）
- IC 胜率 > 55%（IC > 0 的天数占比）
- 同一周期至少有 20 个可度量的 IC 评价日
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_MIN_IC = 0.03
_DEFAULT_MIN_WIN_RATE = 0.55
_DEFAULT_MIN_DAYS = 20
_FALLBACK_FACTORS = ["momentum", "value", "quality", "growth", "volatility", "reversal"]
_BUILTIN_FACTOR_NAMES = frozenset(_FALLBACK_FACTORS)


async def select_effective_factors(
    db: Any,
    *,
    min_ic: float = _DEFAULT_MIN_IC,
    min_win_rate: float = _DEFAULT_MIN_WIN_RATE,
    min_days: int = _DEFAULT_MIN_DAYS,
    max_factors: int = 20,
) -> list[str]:
    """从 factor_ic_history 自动筛选有效因子。

    Returns:
        按合格周期的 Rank IC 均值绝对值降序返回因子名。无合格结果时返回默认列表。
    """
    acquire = getattr(db, "acquire", None)
    if not callable(acquire):
        return list(_FALLBACK_FACTORS)

    try:
        async with db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT
                    factor_name,
                    AVG(rank_ic) AS avg_rank_ic,
                    AVG(CASE WHEN ic_value > 0 THEN 1.0 ELSE 0.0 END) AS ic_win_rate
                FROM factor_ic_history
                WHERE ic_date BETWEEN date('now', '-90 days') AND date('now')
                  AND ic_value IS NOT NULL AND rank_ic IS NOT NULL
                GROUP BY factor_name, period
                HAVING COUNT(DISTINCT ic_date) >= $1
                """,
                min_days,
            )
    except Exception as exc:
        logger.debug("select_effective_factors: query failed: %s", exc)
        return list(_FALLBACK_FACTORS)

    if not rows:
        return list(_FALLBACK_FACTORS)

    effective: dict[str, float] = {}
    for r in rows:
        row = dict(r)
        rank_ic_strength = abs(float(row.get("avg_rank_ic") or 0))
        win_rate = float(row.get("ic_win_rate") or 0)
        factor_name = str(row.get("factor_name") or "").strip()

        if not factor_name:
            continue
        # 跳过 factor_candidate: 前缀的种子因子（z-score，不是真实因子）
        # Mined display labels were reused across different formulas. Bound
        # evidence keys belong to the pool/DSL path, not a built-in factor name.
        # Generic research reads only the fixed built-in calculator names.
        # Mined labels and evidence keys are consumed by the pool/DSL path;
        # accepting arbitrary names here would reintroduce label collisions.
        if factor_name not in _BUILTIN_FACTOR_NAMES:
            continue
        if rank_ic_strength >= min_ic and win_rate >= min_win_rate:
            effective[factor_name] = max(effective.get(factor_name, 0.0), rank_ic_strength)

    if not effective:
        logger.info("select_effective_factors: no factors passed threshold, using fallback")
        return list(_FALLBACK_FACTORS)

    result = sorted(effective, key=lambda name: (-effective[name], name))[:max_factors]
    logger.info(
        "select_effective_factors: %d effective factors (top: %s)",
        len(result), result[:5],
    )
    return result


__all__ = ["select_effective_factors"]

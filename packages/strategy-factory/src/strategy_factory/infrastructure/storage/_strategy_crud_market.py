"""工厂每日快照的读写及字段转换。"""

import json
import logging
from typing import List, Optional

from aiask_quant_core.storage.sqlite.repository import storage_keywords
from aiask_quant_core.storage.sqlite.strategy_factory_json_budget import (
    bounded_json_text,
    strategy_json_field_max_bytes,
)

logger = logging.getLogger(__name__)


class _StrategyCrudMarketMixin:
    @storage_keywords(snapshot="data")
    async def save_daily_snapshot(self, snapshot_date, data: dict) -> None:
        normalized_snapshot_date = self._coerce_date(snapshot_date)
        if normalized_snapshot_date is None:
            raise ValueError("snapshot_date is required")
        async with self.acquire() as conn:
            await conn.execute(
                """INSERT INTO daily_snapshot_history
                   (snapshot_date, fear_greed_index, fg_components, factor_ic, factor_ic_trend, factor_research,
                    north_fund_3d_net, margin_5d_change_pct, hot_sectors, cold_sectors,
                    listed_count, category_counts, summary, completeness, sources,
                    parameter_distribution_samples, parameter_distribution_summary,
                    failure_reasons, missing_fields, degraded)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                           $11, $12, $13, $14, $15, $16, $17,
                           $18, $19, $20)
                   ON CONFLICT (snapshot_date) DO UPDATE SET
                    fear_greed_index = EXCLUDED.fear_greed_index,
                    fg_components = EXCLUDED.fg_components,
                    factor_ic = EXCLUDED.factor_ic,
                    factor_ic_trend = EXCLUDED.factor_ic_trend,
                    factor_research = EXCLUDED.factor_research,
                    north_fund_3d_net = EXCLUDED.north_fund_3d_net,
                    margin_5d_change_pct = EXCLUDED.margin_5d_change_pct,
                    hot_sectors = EXCLUDED.hot_sectors,
                    cold_sectors = EXCLUDED.cold_sectors,
                    listed_count = EXCLUDED.listed_count,
                    category_counts = EXCLUDED.category_counts,
                    summary = EXCLUDED.summary,
                    completeness = EXCLUDED.completeness,
                    sources = EXCLUDED.sources,
                    parameter_distribution_samples = EXCLUDED.parameter_distribution_samples,
                    parameter_distribution_summary = EXCLUDED.parameter_distribution_summary,
                    failure_reasons = EXCLUDED.failure_reasons,
                    missing_fields = EXCLUDED.missing_fields,
                    degraded = EXCLUDED.degraded
                """,
                normalized_snapshot_date,
                data.get("fear_greed_index"),
                json.dumps(data.get("fg_components") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("factor_ic") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("factor_ic_trend") or {}, ensure_ascii=False, default=str),
                bounded_json_text(
                    "daily_snapshot_history.factor_research",
                    data.get("factor_research") or {},
                    max_bytes=strategy_json_field_max_bytes(),
                ),
                data.get("north_fund_3d_net"),
                data.get("margin_5d_change_pct"),
                json.dumps(data.get("hot_sectors") or [], ensure_ascii=False, default=str),
                json.dumps(data.get("cold_sectors") or [], ensure_ascii=False, default=str),
                data.get("listed_count", 0),
                json.dumps(data.get("category_counts") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("summary") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("completeness") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("sources") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("parameter_distribution_samples") or [], ensure_ascii=False, default=str),
                json.dumps(data.get("parameter_distribution_summary") or {}, ensure_ascii=False, default=str),
                json.dumps(data.get("failure_reasons") or [], ensure_ascii=False, default=str),
                json.dumps(data.get("missing_fields") or [], ensure_ascii=False, default=str),
                bool(data.get("degraded")),
            )

    def _decode_daily_snapshot(self, row: dict) -> dict:
        result = dict(row)
        for key in (
            "fg_components",
            "factor_ic",
            "factor_ic_trend",
            "factor_research",
            "category_counts",
            "summary",
            "completeness",
            "sources",
            "parameter_distribution_summary",
        ):
            result[key] = self._decode_json_field(result.get(key), {})
        for key in (
            "hot_sectors",
            "cold_sectors",
            "parameter_distribution_samples",
            "failure_reasons",
            "missing_fields",
        ):
            result[key] = self._decode_json_field(result.get(key), [])
        fg_level = result.get("fg_level")
        if not fg_level:
            fg_value = result.get("fear_greed_index")
            try:
                fg_numeric = int(fg_value)
            except Exception:
                fg_numeric = 50
            fg_level = "greed" if fg_numeric >= 70 else ("fear" if fg_numeric <= 30 else "neutral")
            result["fg_level"] = fg_level
        result.setdefault("date", str(result.get("snapshot_date") or ""))
        result.setdefault("fear_greed", result.get("fear_greed_index"))
        result.setdefault("sentiment", fg_level)
        result["north_fund"] = dict(result.get("north_fund") or {})
        result["north_fund"].setdefault("net_3d", result.get("north_fund_3d_net"))
        return result

    async def get_daily_snapshot(self, snapshot_date = None) -> Optional[dict]:
        normalized_snapshot_date = None if snapshot_date is None else self._coerce_date(snapshot_date)
        if snapshot_date is not None and normalized_snapshot_date is None:
            raise ValueError("snapshot_date is invalid")
        async with self.acquire() as conn:
            if normalized_snapshot_date is None:
                row = await conn.fetchrow(
                    """
                    SELECT * FROM daily_snapshot_history
                    ORDER BY snapshot_date DESC
                    LIMIT 1
                    """
                )
            else:
                row = await conn.fetchrow(
                    """
                    SELECT * FROM daily_snapshot_history
                    WHERE snapshot_date = $1
                    LIMIT 1
                    """,
                    normalized_snapshot_date,
                )
        if not row:
            return None
        return self._decode_daily_snapshot(dict(row))

    async def list_daily_snapshots(
        self,
        limit: int = 20,
        start_date = None,
        end_date = None,
    ) -> List[dict]:
        normalized_start_date = None if start_date is None else self._coerce_date(start_date)
        normalized_end_date = None if end_date is None else self._coerce_date(end_date)
        if start_date is not None and normalized_start_date is None:
            raise ValueError("start_date is invalid")
        if end_date is not None and normalized_end_date is None:
            raise ValueError("end_date is invalid")
        async with self.acquire() as conn:
            sql = "SELECT * FROM daily_snapshot_history WHERE 1=1"
            params: list = []
            idx = 1
            if normalized_start_date is not None:
                sql += f" AND snapshot_date >= ${idx}"
                params.append(normalized_start_date)
                idx += 1
            if normalized_end_date is not None:
                sql += f" AND snapshot_date <= ${idx}"
                params.append(normalized_end_date)
                idx += 1
            sql += f" ORDER BY snapshot_date DESC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 20), 200)))
            rows = await conn.fetch(sql, *params)
        return [self._decode_daily_snapshot(dict(row)) for row in rows]

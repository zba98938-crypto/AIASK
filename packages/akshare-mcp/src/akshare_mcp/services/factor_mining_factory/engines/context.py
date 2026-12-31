"""DB-backed mining context for factor search engines."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from datetime import date, datetime
from typing import Any, Optional
import logging

logger = logging.getLogger(__name__)


MIN_VALIDATION_UNIVERSE_SIZE = 120
TARGET_VALIDATION_UNIVERSE_SIZE = 300
MIN_UNIVERSE_BARS = 500
MAX_LATEST_DATE_LAG_DAYS = 3
MAX_MISSING_ROW_RATIO = 0.05


@dataclass
class MiningContext:
    """Context required by factor mining engines."""

    codes: list[str] = field(default_factory=list)
    validation_codes: list[str] = field(default_factory=list)
    active_pool_size: int = 0
    active_pool_families: dict[str, int] = field(default_factory=dict)
    pool_decay_rate: float = 0.0
    seed_factors: list[dict[str, Any]] = field(default_factory=list)
    success_patterns: list[dict[str, Any]] = field(default_factory=list)
    failure_patterns: list[dict[str, Any]] = field(default_factory=list)
    market_regime: str = "unknown"
    state_features: dict[str, float] = field(default_factory=dict)
    data_source: str = "sqlite"
    data_warnings: list[str] = field(default_factory=list)
    validation_universe_health: dict[str, Any] = field(default_factory=dict)
    alpha_blueprints: list[dict[str, Any]] = field(default_factory=list)
    failed_pattern_memory: list[dict[str, Any]] = field(default_factory=list)
    successful_pattern_memory: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    async def build(
        cls,
        *,
        db: Any,
        codes: list[str] | None = None,
        active_pool: Optional[Any] = None,
    ) -> "MiningContext":
        """Build context from SQLite only."""
        from ...factor_candidate_seed import _EXPRESSION_BY_FACTOR

        warnings: list[str] = []
        requested_codes = [
            str(code).strip()
            for code in list(codes or [])
            if str(code).strip()
        ]
        universe_rows, health = await cls._load_validation_universe(
            db,
            requested_codes=requested_codes,
            explicit_scope=bool(codes),
        )
        if not universe_rows:
            warnings.append("healthy_validation_universe_empty")

        resolved_codes = list(
            dict.fromkeys(
                str((row or {}).get("code") or "").strip()
                for row in universe_rows
                if str((row or {}).get("code") or "").strip()
            )
        )
        if not resolved_codes:
            warnings.append("no_stock_universe_in_db")

        validation_codes = cls._stratified_sample(universe_rows)
        if len(validation_codes) < MIN_VALIDATION_UNIVERSE_SIZE:
            warnings.append("validation_universe_insufficient")
        health["selected_validation_count"] = len(validation_codes)
        selected = set(validation_codes)
        snapshot = health["selection_snapshot"]
        snapshot["selected"] = list(validation_codes)
        snapshot["not_sampled"] = sorted(set(resolved_codes) - selected)
        health["selection_sha256"] = sha256(json.dumps(
            snapshot, sort_keys=True, allow_nan=False, separators=(",", ":"),
        ).encode()).hexdigest()

        seed_factors = []
        for name, (expr, inputs) in list(_EXPRESSION_BY_FACTOR.items())[:10]:
            seed_factors.append(
                {
                    "name": name,
                    "expression_dsl": expr,
                    "inputs": inputs,
                    "family": name.split("_")[0] if "_" in name else name,
                }
            )

        pool_size = 0
        pool_families: dict[str, int] = {}
        decay_rate = 0.0
        if active_pool is not None:
            pool_size = active_pool.size
            pool_families = active_pool.family_distribution
            decay_rate = active_pool.avg_decay_rate

        from ..blueprints import AlphaBlueprintLibrary

        alpha_blueprints = AlphaBlueprintLibrary().build_context_blueprints()

        return cls(
            codes=resolved_codes,
            validation_codes=validation_codes,
            active_pool_size=pool_size,
            active_pool_families=pool_families,
            pool_decay_rate=decay_rate,
            seed_factors=seed_factors,
            market_regime="unknown",
            data_warnings=warnings,
            validation_universe_health=health,
            alpha_blueprints=alpha_blueprints,
        )

    @classmethod
    async def _load_validation_universe(
        cls,
        db: Any,
        *,
        requested_codes: list[str],
        explicit_scope: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        rows = await cls._fetch_kline_health_rows(db)
        source_failed = rows is None
        indexed = {str(row["code"]).strip(): row for row in rows or [] if row.get("code")}
        stocks = {code: row for code, row in indexed.items() if cls._in_stock_scope(code)}
        requested = set(requested_codes)
        explicit_scope = explicit_scope or bool(requested)
        universe = sorted(requested if explicit_scope else stocks)
        main_date = cls._main_trade_date(list(stocks.values()))
        members: dict[str, dict[str, Any]] = {}
        rejected: dict[str, str] = {}
        eligible: list[dict[str, Any]] = []
        for code in universe:
            row = stocks.get(code, {})
            bars = cls._safe_int(row.get("bars"))
            count = cls._safe_int(row.get("row_count", bars))
            latest = cls._parse_date(row.get("latest_date"))
            missing_ratio = cls._safe_float(row.get("missing_ratio"))
            cap = cls._safe_float(row.get("market_cap"))
            status = str(row.get("list_status") or "").strip().upper()
            member = {
                "catalog_present": bool(row.get("stock_code")) if not source_failed else None,
                "list_status": status or None,
                "rows": count if not source_failed else None,
                "bars": bars if not source_failed else None,
                "first_date": row.get("first_date"),
                "latest_date": latest.isoformat() if latest else None,
                "missing_ratio": missing_ratio if count else None,
                "market_cap": cap if row.get("market_cap") is not None and math.isfinite(cap) else None,
                "industry": row.get("industry") or None,
                "market": row.get("market") or None,
                "last_update": row.get("last_update"),
                # A database update is not a publication or observation timestamp.
                "availability": "unknown",
            }
            members[code] = member
            reason = None
            if not cls._in_stock_scope(code):
                reason = "outside_stock_scope"
            elif source_failed:
                reason = "health_query_unavailable"
            elif status in {"D", "DELISTED", "退市", "终止上市", "已退市"}:
                reason = "delisted"
            elif status in {"P", "暂停上市", "SUSPENDED"}:
                reason = "listing_suspended"
            elif not count:
                reason = "missing_kline_history"
            elif count != bars:
                reason = "duplicate_trade_dates"
            elif bars < MIN_UNIVERSE_BARS:
                reason = "bars_below_min"
            elif not latest or not main_date:
                reason = "latest_date_missing"
            elif abs((main_date - latest).days) > MAX_LATEST_DATE_LAG_DAYS:
                reason = "latest_date_stale"
            elif missing_ratio > MAX_MISSING_ROW_RATIO:
                reason = "field_missing_ratio_high"
            if reason:
                rejected[code] = reason
                member["reason"] = reason
                continue
            eligible.append({**member, "code": code, "market_cap": member["market_cap"] or 0.0})

        eligible.sort(key=lambda item: (
            item["industry"] or "", item["market"] or "", -item["market_cap"], item["code"],
        ))
        latest_date = main_date.isoformat() if main_date else None
        n = len(eligible)
        reject_reasons = dict(Counter(rejected.values()))
        if source_failed and not universe:
            reject_reasons["health_query_unavailable"] = 1
        snapshot = {
            "version": "factor_mining.selection.v1",
            "source_status": "source_failed" if source_failed else "measured",
            "scope": "requested" if explicit_scope else "stock_catalog_and_daily_bars",
            "latest_date": latest_date,
            "policy": {
                "min_bars": MIN_UNIVERSE_BARS, "min_required": MIN_VALIDATION_UNIVERSE_SIZE,
                "max_lag_days": MAX_LATEST_DATE_LAG_DAYS, "max_missing_ratio": MAX_MISSING_ROW_RATIO,
                "target": TARGET_VALIDATION_UNIVERSE_SIZE,
                "sampling": "round_robin_industry_market_cap_desc_code_asc",
            },
            "members": members,
        }
        return eligible, {
            "scope": "conditional_sample", "point_in_time": False,
            "historical_membership": "unknown", "revision_history": "unknown",
            "sample_denominator": None if source_failed and not explicit_scope else len(universe),
            "eligible_count": n, "latest_date": latest_date,
            "latest_date_coverage": round(sum(r["latest_date"] == latest_date for r in eligible) / n, 4) if n else 0.0,
            "avg_bars": round(sum(r["bars"] for r in eligible) / n, 4) if n else 0.0,
            "avg_field_coverage": round(1.0 - sum(r["missing_ratio"] for r in eligible) / n, 4) if n else 0.0,
            "rejected_codes": rejected, "reject_reasons": reject_reasons,
            "total_codes_seen": len(stocks), "requested_count": len(requested),
            "min_required": MIN_VALIDATION_UNIVERSE_SIZE, "target_count": TARGET_VALIDATION_UNIVERSE_SIZE,
            "min_bars": MIN_UNIVERSE_BARS, "selection_snapshot": snapshot,
        }

    @staticmethod
    def _in_stock_scope(code: str) -> bool:
        return (len(code) == 6 and code.isascii() and code.isdigit()
                and not code.startswith(("920", "200", "900", "8")))

    @classmethod
    async def _fetch_kline_health_rows(cls, db: Any) -> list[dict[str, Any]] | None:
        # The market schema has evolved. Old local snapshots may lack updated_at
        # and list_status. Read catalog and daily bars in a single statement.
        def query(columns):
            updated = "MAX(k.updated_at)" if "updated_at" in columns else "NULL"
            return f"""
                WITH history AS (
                    SELECT k.code AS symbol, COUNT(*) AS row_count,
                        COUNT(DISTINCT substr(k.time, 1, 10)) AS bars,
                        MIN(substr(k.time, 1, 10)) AS first_date,
                        MAX(substr(k.time, 1, 10)) AS latest_date,
                        AVG(CASE WHEN k.open IS NULL OR k.high IS NULL OR k.low IS NULL
                                OR k.close IS NULL OR k.volume IS NULL OR k.amount IS NULL
                            THEN 1.0 ELSE 0.0 END) AS missing_ratio,
                        {updated} AS last_update
                    FROM kline_1d k GROUP BY k.code
                )
                SELECT h.symbol AS code, h.*, s.* FROM history h
                    LEFT JOIN stocks s ON s.stock_code = h.symbol
                UNION ALL
                SELECT s.stock_code AS code, h.*, s.* FROM stocks s
                    LEFT JOIN history h ON s.stock_code = h.symbol WHERE h.symbol IS NULL
            """
        try:
            if hasattr(db, "acquire"):
                async with db.acquire() as conn:
                    columns = {row["name"] for row in await conn.fetch("PRAGMA table_info(kline_1d)")}
                    return [dict(row) for row in await conn.fetch(query(columns))]
            raw_conn = getattr(db, "conn", None) or getattr(db, "connection", None)
            if raw_conn is not None:
                columns = {r[1] for r in raw_conn.execute("PRAGMA table_info(kline_1d)")}
                cursor = raw_conn.execute(query(columns))
                names = [desc[0] for desc in cursor.description]
                return [dict(zip(names, row)) for row in cursor.fetchall()]
        except Exception as exc:
            logger.warning("Cannot read validation sample metadata: %s", exc)
        return None

    @staticmethod
    def _main_trade_date(rows: list[dict[str, Any]]) -> date | None:
        counts: dict[date, int] = {}
        for row in rows:
            dt = MiningContext._parse_date(row.get("latest_date"))
            if dt:
                counts[dt] = counts.get(dt, 0) + 1
        if not counts:
            return None
        broad_dates = [dt for dt, count in counts.items() if count >= 1000]
        return max(broad_dates or counts.keys())

    @staticmethod
    def _stratified_sample(rows: list[dict[str, Any]]) -> list[str]:
        buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            key = (str(row.get("industry") or ""), str(row.get("market") or ""))
            buckets.setdefault(key, []).append(row)
        for items in buckets.values():
            items.sort(
                key=lambda item: (
                    -float(item.get("market_cap") or 0.0),
                    str(item.get("code") or ""),
                )
            )
        selected: list[str] = []
        bucket_items = sorted(buckets.items(), key=lambda item: item[0])
        while len(selected) < TARGET_VALIDATION_UNIVERSE_SIZE:
            progressed = False
            for _, items in bucket_items:
                if not items:
                    continue
                code = str(items.pop(0).get("code") or "").strip()
                if code and code not in selected:
                    selected.append(code)
                    progressed = True
                    if len(selected) >= TARGET_VALIDATION_UNIVERSE_SIZE:
                        break
            if not progressed:
                break
        return selected

    @staticmethod
    def _parse_date(value: Any) -> date | None:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text[:10]).date()
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/factor_mining_factory/engines/context.py:301: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None

    @staticmethod
    def _safe_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError) as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/factor_mining_factory/engines/context.py:308: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return 0

    @staticmethod
    def _safe_float(value: Any) -> float:
        try:
            return float(value or 0.0)
        except (TypeError, ValueError) as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/factor_mining_factory/engines/context.py:315: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return 0.0

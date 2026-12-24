"""Market data completeness, northbound flows and margin reads."""

from datetime import date
from typing import Any, Dict, List, Optional


class MarketFlowsMixin:
    @staticmethod
    def _stored_float(value: Any) -> Optional[float]:
        """Return a stored number or ``None`` — never a stand-in.

        The rows these readers map have two kinds of column: ones the provider
        publishes and ones it does not. `margin_detail`'s ``rzmre``/``rzche`` and
        ``north_fund_flow``'s ``north_money``/``hgt``/``sgt`` are the second kind —
        written as NULL because no source states them. Coercing those to ``0.0``
        reports "nobody borrowed today" and "northbound flow was zero", which are
        different facts from "not published", and a consumer cannot tell them apart
        afterwards.
        """

        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    async def _get_market_data_quality_gate(
        self,
        data_key: str,
        *,
        min_rows: int = 1,
        max_age_days: int = 10,
    ) -> dict:
        key = str(data_key or "").strip()
        if not key:
            return {
                "data_key": "",
                "status": "missing",
                "row_count": 0,
                "degraded": True,
                "blocked": True,
                "hard_fact_eligible": False,
                "quality_flags": ["missing_data_key"],
                "block_reasons": ["missing_data_key"],
            }
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM tdx_data_completeness WHERE data_key = $1",
                key,
            )
        if not row:
            return {
                "data_key": key,
                "status": "missing",
                "row_count": 0,
                "degraded": True,
                "blocked": True,
                "hard_fact_eligible": False,
                "quality_flags": ["completeness_missing"],
                "block_reasons": ["completeness_missing"],
            }
        payload = dict(row)
        detail = self._decode_json_field(payload.get("detail"), {})
        status = str(payload.get("status") or "unknown").strip().lower() or "unknown"
        row_count = int(payload.get("row_count") or 0)
        as_of_date = self._coerce_date(payload.get("as_of_date"))
        age_days = None
        flags: list[str] = []
        reasons: list[str] = []
        if status != "ok":
            flags.append(f"status:{status}")
            reasons.append(f"status:{status}")
        if row_count < max(1, int(min_rows or 1)):
            flags.append("insufficient_rows")
            reasons.append("insufficient_rows")
        if as_of_date is None:
            flags.append("as_of_date_missing")
            reasons.append("as_of_date_missing")
        else:
            age_days = max(0, (date.today() - as_of_date).days)
            if age_days > max(0, int(max_age_days or 0)):
                flags.append("stale")
                reasons.append("stale")
        blocked = bool(reasons)
        return {
            "data_key": key,
            "status": status,
            "row_count": row_count,
            "as_of_date": as_of_date,
            "age_days": age_days,
            "max_age_days": max_age_days,
            "detail": detail if isinstance(detail, dict) else {},
            "degraded": blocked,
            "blocked": blocked,
            "hard_fact_eligible": not blocked,
            "quality_flags": flags,
            "block_reasons": reasons,
        }

    async def _get_margin_detail_suffix_coverage(self, end_date = None) -> dict:
        normalized_end_date = self._coerce_date(end_date) or date.today()
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT
                    CASE
                        WHEN ts_code LIKE '%.SH' THEN 'SH'
                        WHEN ts_code LIKE '%.SZ' THEN 'SZ'
                        ELSE 'OTHER'
                    END AS suffix,
                    COUNT(*) AS row_count,
                    MAX(trade_date) AS as_of_date
                FROM margin_detail
                WHERE trade_date <= $1
                GROUP BY suffix
                """,
                normalized_end_date,
            )
        coverage = {
            str(row.get("suffix") or "OTHER"): {
                "row_count": int(row.get("row_count") or 0),
                "as_of_date": row.get("as_of_date"),
            }
            for row in rows
        }
        missing = [suffix for suffix in ("SH", "SZ") if int((coverage.get(suffix) or {}).get("row_count") or 0) <= 0]
        return {
            "coverage": coverage,
            "missing_suffixes": missing,
            "degraded": bool(missing),
            "blocked": bool(missing),
            "hard_fact_eligible": not bool(missing),
        }

    async def get_north_fund_history(self, days: int = 30, end_date = None) -> List[dict]:
        normalized_end_date = self._coerce_date(end_date) or date.today()
        fetch_limit = max(1, min(int(days or 30), 365))
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT trade_date, north_money, south_money, net_amount, ggt_ss, ggt_sz, hgt, sgt
                FROM north_fund_flow
                WHERE trade_date <= $1
                ORDER BY trade_date DESC
                LIMIT $2
                """,
                normalized_end_date,
                fetch_limit,
            )
        out: List[dict] = []
        for row in rows:
            trade_date = self._coerce_date(row.get("trade_date"))
            if trade_date is None:
                continue
            out.append({
                "trade_date": trade_date,
                # None where the source does not publish, never 0.0: northbound
                # flow has carried no value in any recent row (the disclosure was
                # discontinued), and a zero would read as "flow was flat".
                "north_money": self._stored_float(row.get("north_money")),
                "south_money": self._stored_float(row.get("south_money")),
                "net_amount": self._stored_float(row.get("net_amount")),
                "ggt_ss": self._stored_float(row.get("ggt_ss")),
                "ggt_sz": self._stored_float(row.get("ggt_sz")),
                "hgt": self._stored_float(row.get("hgt")),
                "sgt": self._stored_float(row.get("sgt")),
                "source": "north_fund_flow",
            })
        return out

    async def get_recent_north_fund_summary(self, days: int = 3, sample_limit: int = 5, end_date = None) -> Optional[dict]:
        gate = await self._get_market_data_quality_gate(
            "north_fund_flow",
            min_rows=max(1, int(days or 3)),
            max_age_days=10,
        )
        rows = await self.get_north_fund_history(
            days=max(int(sample_limit or 5), int(days or 3), 1),
            end_date=end_date,
        )
        if gate.get("blocked") or not rows:
            return {
                "days": max(1, int(days or 3)),
                "sample_count": 0,
                "raw_sample_count": len(rows),
                "trade_dates": [],
                "total_net": None,
                "latest_trade_date": gate.get("as_of_date") or (rows[0].get("trade_date") if rows else None),
                "stale_age_days": gate.get("age_days"),
                "stale": "stale" in set(gate.get("quality_flags") or []),
                "source": "north_fund_flow",
                "series": rows,
                "quality": gate,
                "degraded": True,
                "blocked": True,
                "hard_fact_eligible": False,
                "block_reasons": list(gate.get("block_reasons") or ["north_fund_quality_gate_failed"]),
            }
        selected = list(rows[: max(1, int(days or 3))])
        latest_trade_date = rows[0].get("trade_date") if rows else None
        stale_age_days = None
        stale = False
        if isinstance(latest_trade_date, date):
            stale_age_days = max(0, (date.today() - latest_trade_date).days)
            stale = stale_age_days > 7
        # Northbound totals are summed over the days that actually state one.
        # Summing the missing ones as 0.0 would print "northbound net = 0" for a
        # period in which the figure is simply not published any more, and the
        # caller has no way to tell that from a genuinely flat market.
        north_values = [
            self._stored_float(row.get("north_money"))
            for row in selected
        ]
        present = [value for value in north_values if value is not None]
        return {
            "days": max(1, int(days or 3)),
            "sample_count": len(rows),
            "trade_dates": [row.get("trade_date") for row in selected],
            "total_net": round(sum(present), 2) if present else None,
            "total_net_basis": {
                "days_requested": len(selected),
                "days_with_north_money": len(present),
                "reason": "" if present else "northbound_not_published",
            },
            "latest_trade_date": latest_trade_date,
            "stale_age_days": stale_age_days,
            "stale": stale,
            "source": "north_fund_flow",
            "quality": gate,
            "degraded": bool(gate.get("degraded")),
            "blocked": bool(gate.get("blocked")),
            "hard_fact_eligible": bool(gate.get("hard_fact_eligible")),
            "block_reasons": list(gate.get("block_reasons") or []),
            "series": [
                {
                    "trade_date": row.get("trade_date"),
                    "north_money": self._stored_float(row.get("north_money")),
                }
                for row in rows
            ],
        }

    async def get_margin_market_history(self, days: int = 30, end_date = None) -> List[dict]:
        gate = await self._get_market_data_quality_gate(
            "margin_market_flow",
            min_rows=1,
            max_age_days=10,
        )
        if gate.get("blocked"):
            return []
        fetch_limit = max(1, min(int(days or 30), 365))
        normalized_end_date = self._coerce_date(end_date) or date.today()
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT trade_date, exchange_id, rzye, rzmre, rzche, rqye, rqmcl, rqyl, rzrqye
                FROM margin_market_flow
                WHERE trade_date <= $1
                ORDER BY trade_date DESC, exchange_id ASC
                LIMIT $2
                """,
                normalized_end_date,
                fetch_limit * 3,
            )
        source = "margin_market_flow"
        normalized_rows: List[Dict[str, Any]] = []
        if rows:
            grouped: Dict[date, Dict[str, Any]] = {}
            for row in rows:
                trade_date = self._coerce_date(row.get("trade_date"))
                if trade_date is None:
                    continue
                bucket = grouped.setdefault(
                    trade_date,
                    {
                        "trade_date": trade_date,
                        "marginBalance": 0.0,
                        "marginBuy": 0.0,
                        "marginRepay": 0.0,
                        "shortBalance": 0.0,
                        "shortSell": 0.0,
                        "shortVolume": 0.0,
                        "totalBalance": 0.0,
                        "source": source,
                        # Which exchanges actually contributed to the sums
                        # below. The table is keyed by (trade_date,
                        # exchange_id) so that SSE and SZSE can coexist, and a
                        # reader that adds up whatever it finds must be able
                        # to tell a two-exchange total from a one-exchange one.
                        "exchanges": set(),
                    },
                )
                exchange_id = str(row.get("exchange_id") or "").strip()
                if exchange_id:
                    bucket["exchanges"].add(exchange_id)
                bucket["marginBalance"] += float(row.get("rzye") or 0.0)
                bucket["marginBuy"] += float(row.get("rzmre") or 0.0)
                bucket["marginRepay"] += float(row.get("rzche") or 0.0)
                bucket["shortBalance"] += float(row.get("rqye") or 0.0)
                bucket["shortSell"] += float(row.get("rqmcl") or 0.0)
                bucket["shortVolume"] += float(row.get("rqyl") or 0.0)
                bucket["totalBalance"] += float(row.get("rzrqye") or 0.0)
            for bucket in grouped.values():
                exchanges = sorted(bucket.pop("exchanges", set()) or [])
                bucket["exchanges"] = exchanges
                missing = [name for name in ("SSE", "SZSE") if name not in exchanges]
                bucket["exchanges_missing"] = missing
                # A one-exchange figure presented as "margin_market_flow" is
                # the same defect as an SH-only number labelled a market
                # total: the reader cannot tell how much of the market it
                # covers.
                bucket["degraded"] = bool(missing)
                if missing:
                    bucket["source"] = (
                        f"{source}({'+'.join(exchanges) or 'none'}; "
                        f"missing {'+'.join(missing)})"
                    )
            normalized_rows = sorted(grouped.values(), key=lambda item: item["trade_date"], reverse=True)

        if normalized_rows:
            return normalized_rows[:fetch_limit]

        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT
                    trade_date,
                    SUM(rzye) AS rzye,
                    SUM(rzmre) AS rzmre,
                    SUM(rzche) AS rzche,
                    SUM(rqye) AS rqye,
                    SUM(rqmcl) AS rqmcl,
                    SUM(rqyl) AS rqyl,
                    SUM(rzrqye) AS rzrqye
                FROM margin_detail
                WHERE trade_date <= $1
                GROUP BY trade_date
                ORDER BY trade_date DESC
                LIMIT $2
                """,
                normalized_end_date,
                fetch_limit,
            )
        out: List[dict] = []
        for row in rows:
            trade_date = self._coerce_date(row.get("trade_date"))
            if trade_date is None:
                continue
            out.append({
                "trade_date": trade_date,
                "marginBalance": self._stored_float(row.get("rzye")),
                # The buy/repay fields are not in the per-security report.
                "marginBuy": self._stored_float(row.get("rzmre")),
                "marginRepay": self._stored_float(row.get("rzche")),
                "shortBalance": self._stored_float(row.get("rqye")),
                "shortSell": self._stored_float(row.get("rqmcl")),
                "shortVolume": self._stored_float(row.get("rqyl")),
                "totalBalance": self._stored_float(row.get("rzrqye")),
                "source": "margin_detail_aggregate",
            })
        return out

    async def get_margin_detail_latest(self, limit: int = 20, ts_code = None, end_date = None) -> List[dict]:
        normalized_end_date = self._coerce_date(end_date) or date.today()
        normalized_ts_code = self._coerce_ts_code(ts_code)
        fetch_limit = max(1, min(int(limit or 20), 500))
        gate = await self._get_market_data_quality_gate(
            "margin_detail",
            min_rows=1,
            max_age_days=10,
        )
        if gate.get("blocked"):
            return []
        if normalized_ts_code is None:
            coverage = await self._get_margin_detail_suffix_coverage(end_date=normalized_end_date)
            if coverage.get("blocked"):
                return []
        async with self.acquire() as conn:
            if normalized_ts_code:
                rows = await conn.fetch(
                    """
                    SELECT trade_date, ts_code, rzye, rqye, rzmre, rqyl, rzche, rqchl, rqmcl, rzrqye
                    FROM margin_detail
                    WHERE trade_date <= $1 AND ts_code = $2
                    ORDER BY trade_date DESC, ts_code ASC
                    LIMIT $3
                    """,
                    normalized_end_date,
                    normalized_ts_code,
                    fetch_limit,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT trade_date, ts_code, rzye, rqye, rzmre, rqyl, rzche, rqchl, rqmcl, rzrqye
                    FROM margin_detail
                    WHERE trade_date <= $1
                    ORDER BY trade_date DESC, ts_code ASC
                    LIMIT $2
                    """,
                    normalized_end_date,
                    fetch_limit,
                )
        out: List[dict] = []
        for row in rows:
            trade_date = self._coerce_date(row.get("trade_date"))
            if trade_date is None:
                continue
            out.append({
                "trade_date": trade_date,
                "ts_code": str(row.get("ts_code") or ""),
                "code": str(row.get("ts_code") or "").split(".", 1)[0],
                "marginBalance": self._stored_float(row.get("rzye")),
                "shortBalance": self._stored_float(row.get("rqye")),
                # Not published by RPTA_WEB_RZRQ_GGMX; None, not 0.0.
                "marginBuy": self._stored_float(row.get("rzmre")),
                "shortVolume": self._stored_float(row.get("rqyl")),
                "marginRepay": self._stored_float(row.get("rzche")),
                "shortRepay": self._stored_float(row.get("rqchl")),
                "shortSell": self._stored_float(row.get("rqmcl")),
                "totalBalance": self._stored_float(row.get("rzrqye")),
                "source": "margin_detail",
            })
        return out

    async def get_margin_ranking(self, top_n: int = 20, sort_by: str = "balance", end_date = None) -> List[dict]:
        normalized_end_date = self._coerce_date(end_date) or date.today()
        fetch_limit = max(1, min(int(top_n or 20), 200))
        gate = await self._get_market_data_quality_gate(
            "margin_detail",
            min_rows=1,
            max_age_days=10,
        )
        coverage = await self._get_margin_detail_suffix_coverage(end_date=normalized_end_date)
        if gate.get("blocked") or coverage.get("blocked"):
            return []
        sort_key = str(sort_by or "balance").lower()
        sort_column_map = {
            "balance": "rzrqye",
            "buy": "rzmre",
            "sell": "rqmcl",
        }
        sort_column = sort_column_map.get(sort_key, "rzrqye")
        sort_expr = f"CASE WHEN {sort_column} IS NULL OR {sort_column} = 'NaN' THEN NULL ELSE {sort_column} END"
        async with self.acquire() as conn:
            latest_trade_date = await conn.fetchval(
                """
                SELECT MAX(trade_date)
                FROM margin_detail
                WHERE trade_date <= $1
                """,
                normalized_end_date,
            )
            if latest_trade_date is None:
                return []
            rows = await conn.fetch(
                f"""
                SELECT trade_date, ts_code, rzye, rqye, rzmre, rqyl, rzche, rqchl, rqmcl, rzrqye
                FROM margin_detail
                WHERE trade_date = $1
                ORDER BY {sort_expr} DESC NULLS LAST, ts_code ASC
                LIMIT $2
                """,
                latest_trade_date,
                fetch_limit,
            )
        out: List[dict] = []
        for row in rows:
            trade_date = self._coerce_date(row.get("trade_date"))
            if trade_date is None:
                continue
            out.append({
                "trade_date": trade_date,
                "ts_code": str(row.get("ts_code") or ""),
                "code": str(row.get("ts_code") or "").split(".", 1)[0],
                "marginBalance": self._stored_float(row.get("rzye")),
                "shortBalance": self._stored_float(row.get("rqye")),
                # Not published by RPTA_WEB_RZRQ_GGMX; None, not 0.0.
                "marginBuy": self._stored_float(row.get("rzmre")),
                "shortVolume": self._stored_float(row.get("rqyl")),
                "marginRepay": self._stored_float(row.get("rzche")),
                "shortRepay": self._stored_float(row.get("rqchl")),
                "shortSell": self._stored_float(row.get("rqmcl")),
                "totalBalance": self._stored_float(row.get("rzrqye")),
                "source": "margin_detail_ranking",
            })
        return out

    async def get_recent_margin_summary(
        self,
        days: int = 10,
        sample_limit: int = 10,
        change_lookback_days: int = 5,
    ) -> Optional[dict]:
        gate = await self._get_market_data_quality_gate(
            "margin_market_flow",
            min_rows=max(1, int(change_lookback_days or 5) + 1),
            max_age_days=10,
        )
        if gate.get("blocked"):
            return {
                "days": max(1, int(days or 10)),
                "sample_count": 0,
                "margin_balance_latest": None,
                "margin_buy_latest": None,
                "margin_balance_change_5d": None,
                "recent_rows": [],
                "series": [],
                "source": "margin_market_flow",
                "quality": gate,
                "degraded": True,
                "blocked": True,
                "hard_fact_eligible": False,
                "block_reasons": list(gate.get("block_reasons") or ["margin_market_quality_gate_failed"]),
            }
        fetch_limit = max(
            int(sample_limit or 10),
            int(days or 10),
            int(change_lookback_days or 5) + 1,
            1,
        )
        normalized_rows = await self.get_margin_market_history(days=fetch_limit)
        if not normalized_rows:
            return {
                "days": max(1, int(days or 10)),
                "sample_count": 0,
                "margin_balance_latest": None,
                "margin_buy_latest": None,
                "margin_balance_change_5d": None,
                "recent_rows": [],
                "series": [],
                "source": "margin_market_flow",
                "quality": gate,
                "degraded": True,
                "blocked": True,
                "hard_fact_eligible": False,
                "block_reasons": ["margin_market_rows_unavailable"],
            }
        source = str((normalized_rows[0] or {}).get("source") or "margin_market_flow")
        detail_gate = await self._get_market_data_quality_gate(
            "margin_detail",
            min_rows=1,
            max_age_days=10,
        )
        detail_coverage = await self._get_margin_detail_suffix_coverage()

        latest = normalized_rows[0]
        older = normalized_rows[min(max(int(change_lookback_days or 5), 1), len(normalized_rows) - 1)]
        latest_balance = float(latest.get("marginBalance") or 0.0)
        older_balance = float(older.get("marginBalance") or 0.0)
        change_5d = None
        if older_balance > 0:
            change_5d = round((latest_balance - older_balance) / older_balance * 100, 2)
        stale_age_days = max(0, (date.today() - latest["trade_date"]).days) if isinstance(latest.get("trade_date"), date) else None
        stale = bool(stale_age_days is not None and stale_age_days > 7)
        return {
            "days": max(1, int(days or 10)),
            "sample_count": len(normalized_rows),
            "latest_trade_date": latest.get("trade_date"),
            "stale_age_days": stale_age_days,
            "stale": stale,
            "source": source,
            "quality": gate,
            "detail_quality": detail_gate,
            "detail_coverage": detail_coverage,
            "degraded": bool(gate.get("degraded") or detail_gate.get("degraded") or detail_coverage.get("degraded")),
            "blocked": bool(gate.get("blocked")),
            "hard_fact_eligible": bool(gate.get("hard_fact_eligible")),
            "block_reasons": list(gate.get("block_reasons") or []),
            "margin_balance_latest": round(latest_balance, 2),
            "margin_buy_latest": round(float(latest.get("marginBuy") or 0.0), 2),
            "margin_balance_change_5d": change_5d,
            "recent_rows": normalized_rows[: max(1, min(fetch_limit, 5))],
            "series": normalized_rows[:fetch_limit],
        }

"""事件、主题、暴露和行情确认的本地后备。"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from .definitions import EXTENDED_THEME_LIBRARY, _THEME_LOOKUP


def _sector_item_name(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return ""
    for key in ("group", "name", "sector", "theme_name", "label"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def _snapshot_sector_names(snapshot: dict[str, Any], input_data: dict[str, Any]) -> list[str]:
    hot_sectors = list(
        (snapshot.get("hot_sectors") or input_data.get("market_snapshot", {}).get("sectors")) or []
    )
    names: list[str] = []
    for sector_item in hot_sectors[:8]:
        name = _sector_item_name(sector_item)
        if name and name not in names:
            names.append(name)
    return names


async def _fallback_event_recognition(db: Any, input_data: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """使用 LocalEventDrivenResearchEngine 的规则检测作为 fallback。"""
    from strategy_factory.api import get_local_event_engine

    engine = get_local_event_engine()
    result = await engine.refresh(db, snapshot=snapshot)
    events: list[dict[str, Any]] = []
    # 从 event_engine 结果中提取活跃事件
    for cluster in list(result.get("event_clusters") or []):
        theme_code = str(cluster.get("theme_code") or "").strip()
        if not theme_code:
            continue
        events.append({
            "event_id": cluster.get("event_id", f"local_{theme_code}"),
            "theme_code": theme_code,
            "event_type": "theme_rotation",
            "title": cluster.get("theme_name") or theme_code,
            "severity": 3,
            "affected_sectors": list(cluster.get("affected_sectors") or []),
            "evidence": [cluster.get("direction_reason") or "rule-based detection"],
        })
    # 如果 event_engine 没有返回 event_clusters，从 market_internals 推断
    if not events:
        internals = dict(result.get("market_internals") or {})
        hot_sectors = list(internals.get("hot_sectors") or [])
        for sector_info in hot_sectors[:5]:
            name = str(sector_info if isinstance(sector_info, str) else (sector_info or {}).get("group", "")).strip()
            if not name:
                continue
            # 尝试匹配主题库
            matched_code = _match_sector_to_theme(name)
            events.append({
                "event_id": f"local_hot_{name}",
                "theme_code": matched_code or "unknown",
                "event_type": "sector_rotation",
                "title": f"{name}板块活跃",
                "severity": 2,
                "affected_sectors": [name],
                "evidence": ["rule-based hot sector detection"],
            })
    return {"events": events[:5]}


async def _fallback_theme_propagation(db: Any, input_data: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """基于主题库的关键词匹配做简单传导推断。

    当 events 为空（并行 pipeline 模式下 event_recognition 尚未完成时）
    自动降级为从 snapshot 热门板块推断主题，保证输出非空。
    """
    events = list(input_data.get("events") or [])
    themes: list[dict[str, Any]] = []
    for ev in events:
        theme_code = str(ev.get("theme_code") or "").strip()
        theme_info = _THEME_LOOKUP.get(theme_code, {})
        parent = theme_info.get("parent", "")
        themes.append({
            "theme_code": theme_code,
            "theme_name": theme_info.get("name", theme_code),
            "source_event_id": ev.get("event_id", ""),
            "propagation_chain": [parent, theme_code] if parent else [theme_code],
            "direction": "bullish" if ev.get("severity", 3) <= 3 else "bearish",
            "confidence": 0.5,
        })

    if not themes:
        # 并行模式降级：从 snapshot 热门板块匹配主题库
        for name in _snapshot_sector_names(snapshot, input_data)[:6]:
            if not name:
                continue
            matched_code = _match_sector_to_theme(name)
            if not matched_code:
                continue
            theme_info = _THEME_LOOKUP.get(matched_code, {})
            parent = theme_info.get("parent", "")
            themes.append({
                "theme_code": matched_code,
                "theme_name": theme_info.get("name", matched_code),
                "source_event_id": f"snapshot_sector_{matched_code}",
                "propagation_chain": [parent, matched_code] if parent else [matched_code],
                "direction": "bullish",
                "confidence": 0.4,
            })

    return {"themes": themes}


async def _fallback_exposure_mapping(db: Any, input_data: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """使用 opportunity.py 的规则扫描做板块→成分股映射。"""
    themes = list(input_data.get("themes") or [])
    if not themes:
        # Phase-1 并行时 exposure_mapping 拿不到 theme_propagation 输出，
        # 需要直接从 snapshot 的热门板块自举主题线索。
        for name in _snapshot_sector_names(snapshot, input_data)[:6]:
            matched_code = _match_sector_to_theme(name)
            theme_info = _THEME_LOOKUP.get(matched_code, {})
            themes.append({
                "theme_code": matched_code or f"snapshot_sector_{name}",
                "theme_name": theme_info.get("name", name) or name,
                "sector_hint": name,
            })

    # 尝试从 DB 加载股票池并按主题关键词匹配
    from strategy_factory.api import call_optional_async
    universe = await call_optional_async(db, "list_stock_universe", limit=200, offset=0, default=[])

    normalized_universe = [
        {
            "code": str((row or {}).get("code") or "").strip(),
            "text": " ".join(
                [
                    str((row or {}).get("name") or "").lower(),
                    str((row or {}).get("industry") or "").lower(),
                    str((row or {}).get("sector") or "").lower(),
                ]
            ),
        }
        for row in list(universe or [])
    ]

    def _map_theme(th: dict[str, Any]) -> Optional[dict[str, Any]]:
        theme_code = str(th.get("theme_code") or "").strip()
        theme_info = _THEME_LOOKUP.get(theme_code, {})
        sector_hint = str(th.get("sector_hint") or th.get("theme_name") or "").strip()
        aliases = [
            str(alias or "").strip().lower()
            for alias in list(theme_info.get("aliases") or [])
            if str(alias or "").strip()
        ]
        if sector_hint:
            aliases.extend(
                [
                    sector_hint.lower(),
                    sector_hint.replace("板块", "").strip().lower(),
                ]
            )
        aliases = list(dict.fromkeys([alias for alias in aliases if alias]))
        if not aliases:
            return None
        matched_symbols: list[str] = []
        for row in normalized_universe:
            text = str(row.get("text") or "")
            if any(alias in text for alias in aliases):
                code = str(row.get("code") or "").strip()
                if code:
                    matched_symbols.append(code)
            if len(matched_symbols) >= 6:
                break
        if matched_symbols:
            return {
                "theme_code": theme_code,
                "target_symbols": matched_symbols,
                "sector": theme_info.get("name", sector_hint or theme_code),
                "exposure_type": "direct_beneficiary",
                "weight": 0.5,
            }
        return None
    exposures = [
        item
        for item in await asyncio.gather(*[asyncio.to_thread(_map_theme, th) for th in themes])
        if item
    ]
    return {"exposures": exposures}


async def _fallback_market_confirmation(db: Any, input_data: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """使用技术面扫描逻辑做确认。"""
    from strategy_factory.api import call_optional_async

    exposures = list(input_data.get("exposures") or [])
    symbol_jobs: list[tuple[str, str]] = []
    for exp in exposures:
        theme_code = str(exp.get("theme_code") or "").strip()
        for symbol in list(exp.get("target_symbols") or [])[:4]:
            symbol_jobs.append((theme_code, symbol))
    if not symbol_jobs:
        research_task = dict(input_data.get("research_task") or {})
        stock_pool = dict(research_task.get("stock_pool") or {})
        fallback_symbols: list[str] = []
        for raw_value in (
            research_task.get("target_symbols"),
            stock_pool.get("symbols"),
            stock_pool.get("codes"),
        ):
            values = list(raw_value or []) if isinstance(raw_value, (list, tuple, set)) else [raw_value]
            for symbol in values:
                token = str(symbol or "").strip()
                if token and token not in fallback_symbols:
                    fallback_symbols.append(token)
        theme_code = str(
            research_task.get("theme_code")
            or research_task.get("candidate_family")
            or "target_context"
        ).strip() or "target_context"
        for symbol in fallback_symbols[:6]:
            symbol_jobs.append((theme_code, symbol))

    if not symbol_jobs:
        return {
            "confirmations": [
                {
                    "theme_code": "target_context",
                    "symbol": "UNKNOWN",
                    "confirmed": False,
                    "signal_strength": "weak",
                    "entry_timing": "avoid",
                    "risk_level": "high",
                    "fallback_reason": "market_confirmation_no_exposure_or_target_symbols",
                }
            ]
        }

    async def _load_symbol_klines(symbol: str) -> list[dict[str, Any]]:
        try:
            return list(await call_optional_async(db, "get_klines", symbol, limit=30, default=[]))
        except TypeError:
            return list(await call_optional_async(db, "get_klines", symbol, default=[]))

    kline_payloads = await asyncio.gather(
        *[_load_symbol_klines(symbol) for _theme_code, symbol in symbol_jobs],
        return_exceptions=True,
    )

    confirmations: list[dict[str, Any]] = []
    for (theme_code, symbol), kline_payload in zip(symbol_jobs, kline_payloads):
        if isinstance(kline_payload, Exception):
            klines = []
        else:
            klines = list(kline_payload or [])
        confirmed = False
        signal_strength = "weak"
        if len(klines) >= 5:
            closes = [float(k.get("close") or 0) for k in klines if k.get("close") is not None]
            if len(closes) >= 5:
                ma5 = sum(closes[-5:]) / 5
                ma20 = sum(closes[-20:]) / max(len(closes[-20:]), 1) if len(closes) >= 20 else sum(closes) / len(closes)
                last_close = closes[-1]
                # 简单确认: 价格在均线上方且短均线>长均线
                if last_close > ma20 and ma5 > ma20:
                    confirmed = True
                    signal_strength = "moderate"
                if last_close > ma5 > ma20:
                    signal_strength = "strong"
        confirmations.append({
            "theme_code": theme_code,
            "symbol": symbol,
            "confirmed": confirmed,
            "signal_strength": signal_strength,
            "entry_timing": "immediate" if confirmed else "avoid",
            "risk_level": "medium",
            "fallback_reason": "market_confirmation_local_rules",
        })
    return {"confirmations": confirmations}


def _match_sector_to_theme(sector_name: str) -> str:
    """将板块名称匹配到主题库中的 theme_code。"""
    sector_lower = sector_name.lower()
    for theme in EXTENDED_THEME_LIBRARY:
        for alias in list(theme.get("aliases") or []):
            if alias.lower() in sector_lower or sector_lower in alias.lower():
                return theme["theme_code"]
    return ""

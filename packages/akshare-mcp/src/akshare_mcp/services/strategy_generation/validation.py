"""按阶段规范化服务响应，区分合法空值和错误格式。"""
from __future__ import annotations

import logging
from typing import Any, Callable

from .definitions import EXTENDED_THEME_LIBRARY, _THEME_LOOKUP

logger = logging.getLogger(__name__)


def _try_find_list(output: dict[str, Any], primary_key: str, alt_keys: tuple[str, ...] = ()) -> list[Any] | None:
    """尝试从 LLM 输出中提取目标列表，容忍常见的键名变体。

    处理策略:
    1. 精确匹配 primary_key
    2. 尝试 alt_keys 别名
    3. 如果 output 只有 1 个 key 且其值是非空 list，直接采用
    4. 如果整个 output 看起来像是单个 item（含 theme_code/target_symbols 等关键字段），
       将其包装成单元素列表
    """
    val = output.get(primary_key)
    if isinstance(val, list) and val:
        return val
    for k in alt_keys:
        val = output.get(k)
        if isinstance(val, list) and val:
            logger.debug("Validator: accepted alt key '%s' instead of '%s'", k, primary_key)
            return val
    # 单 key fallback
    if len(output) == 1:
        only_val = next(iter(output.values()))
        if isinstance(only_val, list) and only_val:
            logger.debug("Validator: accepted single-key fallback for '%s'", primary_key)
            return only_val
    # 单对象兜底：output 里包含 item 字段（如 theme_code/target_symbols）但没包数组
    item_signals = {
        "events": ("event_id", "event_type", "affected_sectors", "evidence"),
        "themes": ("propagation_chain", "theme_name", "source_event_id", "direction"),
        "exposures": ("target_symbols", "exposure_type", "weight", "sector"),
        "confirmations": ("symbol", "confirmed", "signal_strength", "entry_timing"),
        "candidates": ("dsl", "strategy_type", "target_symbols", "tags"),
    }
    signals = item_signals.get(primary_key, ())
    if signals and any(k in output for k in signals):
        logger.debug("Validator: wrapping singleton object as %s list", primary_key)
        return [dict(output)]
    return None


def _is_valid_empty_list_result(
    output: dict[str, Any], primary_key: str, alt_keys: tuple[str, ...] = ()
) -> bool:
    """判定 output 是否"显式给出了合法的空列表"——LLM 的合法保守输出。

    P0-A:契约(runtime.py)授权 LLM "Use [] only when the input has no usable signal"。
    `_try_find_list` 把空列表判为 falsy 返回 None,validator 又 `if not X: return False`,
    导致 LLM 合法返回 `{"events":[]}` 被误判失败 → 触发 fallback(病灶 A)。
    本函数区分"键存在但为合法空 list"(valid-empty,应放行)与"键缺失/类型错"(真失败)。
    要求:相关 key 之一显式存在且值为 list 类型(空也算),且 output 不含可被包装的单对象信号。
    """
    if not isinstance(output, dict):
        return False
    for key in (primary_key, *alt_keys):
        if key in output and isinstance(output.get(key), list):
            return True
    return False


def _lazy_match_sector_to_theme(sector_name: str) -> str:
    """根据主题库 alias 把板块名匹配到 theme_code。

    为避免与 ``postprocess.py`` 的循环 import（postprocess 依赖 context 的运行
    时片段执行），这里使用本地实现，行为与 postprocess._match_sector_to_theme
    保持一致。
    """
    text = str(sector_name or "").strip().lower()
    if not text:
        return ""
    for theme in EXTENDED_THEME_LIBRARY:
        for alias in list(theme.get("aliases") or []):
            a = str(alias or "").strip().lower()
            if not a:
                continue
            if a in text or text in a:
                return str(theme.get("theme_code") or "")
    return ""


def _is_a_share_symbol(text: str) -> bool:
    """快速识别 6 位 A 股股票代码。"""
    cleaned = str(text or "").strip()
    return cleaned.isdigit() and len(cleaned) == 6


def _coerce_event_string(item: str) -> dict[str, Any] | None:
    """把字符串形态的 event 升级为最小合法 event 对象。"""
    text = str(item or "").strip()
    if not text:
        return None
    matched_code = _lazy_match_sector_to_theme(text)
    theme_code = matched_code or "unknown"
    info = _THEME_LOOKUP.get(theme_code, {})
    title = info.get("name") or text
    return {
        "event_id": f"llm_str_{theme_code}_{abs(hash(text)) % 10**8}",
        "theme_code": theme_code,
        "event_type": "sector_rotation",
        "title": str(title),
        "severity": 2,
        "affected_sectors": [text],
        "evidence": [f"LLM string-only output: {text}"],
        "_coerced_from_string": True,
    }


def _coerce_theme_string(item: str) -> dict[str, Any] | None:
    """把字符串形态的 theme 升级为最小合法 theme 对象。"""
    text = str(item or "").strip()
    if not text or text.lower() == "theme_code":
        return None
    matched_code = _lazy_match_sector_to_theme(text)
    theme_code = matched_code or "unknown"
    info = _THEME_LOOKUP.get(theme_code, {})
    parent = info.get("parent", "")
    chain: list[str] = []
    if parent:
        chain.append(parent)
    chain.append(theme_code)
    return {
        "theme_code": theme_code,
        "theme_name": info.get("name") or text,
        "source_event_id": "",
        "propagation_chain": chain,
        "direction": "bullish",
        "confidence": 0.4,
        "_coerced_from_string": True,
    }


def _coerce_exposure_string(item: str, default_theme_code: str = "unknown") -> dict[str, Any] | None:
    """把字符串形态的 exposure 升级为最小合法 exposure 对象。

    - 6 位数字 → 视为股票代码，theme_code 从默认上下文继承
    - 其它字符串 → 视为行业名称，匹配主题库
    """
    text = str(item or "").strip()
    if not text:
        return None
    if _is_a_share_symbol(text):
        return {
            "theme_code": default_theme_code or "unknown",
            "target_symbols": [text],
            "sector": "",
            "exposure_type": "direct_beneficiary",
            "weight": 0.5,
            "_coerced_from_string": True,
        }
    matched_code = _lazy_match_sector_to_theme(text)
    theme_code = matched_code or "unknown"
    info = _THEME_LOOKUP.get(theme_code, {})
    return {
        "theme_code": theme_code,
        "target_symbols": [],
        "sector": info.get("name") or text,
        "exposure_type": "direct_beneficiary",
        "weight": 0.4,
        "_coerced_from_string": True,
    }


def _coerce_string_items(
    items: list[Any],
    coerce_fn: Callable[[str], dict[str, Any] | None],
) -> tuple[list[Any], int, int]:
    """对列表中的字符串元素统一调用 coerce_fn。

    Returns:
        (新列表, 转换成功数量, 转换失败数量)
    """
    coerced_count = 0
    dropped_count = 0
    new_items: list[Any] = []
    for item in items:
        if isinstance(item, str):
            obj = coerce_fn(item)
            if obj is None:
                dropped_count += 1
                continue
            new_items.append(obj)
            coerced_count += 1
        else:
            new_items.append(item)
    return new_items, coerced_count, dropped_count


def _validate_event_recognition(output: dict[str, Any]) -> bool:
    events = _try_find_list(output, "events", ("event_list", "market_events", "results"))
    if not events:
        if _is_valid_empty_list_result(output, "events", ("event_list", "market_events", "results")):
            output["events"] = []  # P0-A: LLM 合法返回空,放行而非 fallback
            return True
        logger.debug("event_recognition validation failed: no 'events' list, keys=%s", list(output.keys()))
        return False
    # 兼容降级：模型偶尔会输出字符串数组，将其规则化为最小合法对象
    has_string = any(isinstance(ev, str) for ev in events)
    if has_string:
        events, coerced, dropped = _coerce_string_items(events, _coerce_event_string)
        if coerced:
            logger.info(
                "event_recognition: coerced %d string events to objects (dropped=%d)",
                coerced, dropped,
            )
    # 回写到标准 key 以便下游消费
    output["events"] = events
    if not events:
        return False
    for ev in events:
        if not isinstance(ev, dict):
            return False
        if not ev.get("theme_code") or not ev.get("event_type"):
            logger.debug("event_recognition item missing theme_code/event_type: %s", list(ev.keys()))
            return False
    return True


def _validate_theme_propagation(output: dict[str, Any]) -> bool:
    themes = _try_find_list(output, "themes", ("theme_list", "propagation", "propagation_result", "results"))
    if not themes:
        if _is_valid_empty_list_result(output, "themes", ("theme_list", "propagation", "propagation_result", "results")):
            output["themes"] = []  # P0-A: LLM 合法返回空,放行而非 fallback
            return True
        logger.debug("theme_propagation validation failed: no 'themes' list, keys=%s", list(output.keys()))
        return False
    # 兼容降级：字符串数组形态
    has_string = any(isinstance(th, str) for th in themes)
    if has_string:
        themes, coerced, dropped = _coerce_string_items(themes, _coerce_theme_string)
        if coerced:
            logger.info(
                "theme_propagation: coerced %d string themes to objects (dropped=%d)",
                coerced, dropped,
            )
    output["themes"] = themes
    if not themes:
        return False
    for th in themes:
        if not isinstance(th, dict):
            return False
        if not th.get("theme_code"):
            logger.debug("theme_propagation item missing theme_code: %s", list(th.keys()))
            return False
    return True


def _validate_exposure_mapping(output: dict[str, Any]) -> bool:
    exposures = _try_find_list(output, "exposures", ("exposure_list", "mappings", "exposure_mapping", "results"))
    if not exposures:
        if _is_valid_empty_list_result(output, "exposures", ("exposure_list", "mappings", "exposure_mapping", "results")):
            output["exposures"] = []  # P0-A: LLM 合法返回空,放行而非 fallback
            return True
        logger.debug("exposure_mapping validation failed: no 'exposures' list, keys=%s", list(output.keys()))
        return False
    # 兼容降级：字符串数组形态（股票代码列表 / 行业名称列表）
    has_string = any(isinstance(exp, str) for exp in exposures)
    if has_string:
        # 默认 theme_code 取 output 顶层（若有）或上游 themes 第一个
        default_theme_code = str(output.get("theme_code") or "").strip() or "unknown"
        exposures, coerced, dropped = _coerce_string_items(
            exposures,
            lambda s: _coerce_exposure_string(s, default_theme_code=default_theme_code),
        )
        if coerced:
            logger.info(
                "exposure_mapping: coerced %d string exposures to objects (dropped=%d)",
                coerced, dropped,
            )
        # 字符串模式下若全是股票代码，target_symbols 仅 1 只，合并到一个 exposure 减少噪音
        symbol_only = [
            exp for exp in exposures
            if exp.get("_coerced_from_string") and exp.get("target_symbols")
            and not exp.get("sector")
        ]
        if len(symbol_only) > 1 and len(symbol_only) == len(exposures):
            merged_symbols: list[str] = []
            for exp in symbol_only:
                for sym in exp.get("target_symbols") or []:
                    if sym not in merged_symbols:
                        merged_symbols.append(sym)
            exposures = [
                {
                    "theme_code": default_theme_code or "unknown",
                    "target_symbols": merged_symbols[:6],
                    "sector": "",
                    "exposure_type": "direct_beneficiary",
                    "weight": 0.5,
                    "_coerced_from_string": True,
                }
            ]
            logger.info(
                "exposure_mapping: merged %d string-only symbol exposures into single exposure",
                len(symbol_only),
            )
    output["exposures"] = exposures
    if not exposures:
        return False
    for exp in exposures:
        if not isinstance(exp, dict):
            return False
        # 容忍 target_symbols 的别名
        if not exp.get("target_symbols"):
            for alt in ("symbols", "stocks", "stock_codes", "targets"):
                if exp.get(alt):
                    exp["target_symbols"] = exp[alt]
                    break
        if not exp.get("theme_code") or not exp.get("target_symbols"):
            logger.debug("exposure_mapping item missing theme_code/target_symbols: %s", list(exp.keys()))
            return False
    return True


def _validate_market_confirmation(output: dict[str, Any]) -> bool:
    confirmations = _try_find_list(output, "confirmations", ("confirmation_list", "confirmed_stocks", "results"))
    if not confirmations:
        if _is_valid_empty_list_result(output, "confirmations", ("confirmation_list", "confirmed_stocks", "results")):
            output["confirmations"] = []  # P0-A: 熊市"全部未确认"是最常见合法输出,放行而非 fallback
            return True
        logger.debug("market_confirmation validation failed: no 'confirmations' list, keys=%s", list(output.keys()))
        return False
    output["confirmations"] = confirmations
    for conf in confirmations:
        if not isinstance(conf, dict):
            return False
        # 容忍 symbol 的别名
        if not conf.get("symbol"):
            for alt in ("code", "stock_code", "stock", "ticker"):
                if conf.get(alt):
                    conf["symbol"] = conf[alt]
                    break
        if "confirmed" not in conf or not conf.get("symbol"):
            logger.debug("market_confirmation item missing symbol/confirmed: %s", list(conf.keys()))
            return False
    return True


def _validate_strategy_generation(output: dict[str, Any]) -> bool:
    candidates = _try_find_list(output, "candidates", ("strategies", "strategy_list", "results"))
    if not candidates:
        if _is_valid_empty_list_result(output, "candidates", ("strategies", "strategy_list", "results")):
            # P0-A: LLM 合法判定"本轮无可生成策略"≠LLM 失败。放行为合法空,
            # 让其计入 valid_empty 而非 used_fallback(避免污染 skip_llm 熔断/cooldown);
            # 空 specs 的后续兜底由 staged-empty 路径治理,不靠把本 stage 判失败触发。
            output["candidates"] = []
            return True
        logger.debug("strategy_generation validation failed: no 'candidates' list, keys=%s", list(output.keys()))
        return False
    output["candidates"] = candidates
    for cand in candidates:
        if not isinstance(cand, dict):
            return False
        dsl = cand.get("dsl")
        if not isinstance(dsl, dict) or not dsl.get("entry") or not dsl.get("exit"):
            logger.debug("strategy_generation item missing dsl.entry/exit: %s", list((dsl or {}).keys()) if isinstance(dsl, dict) else "no dsl")
            return False
        # 补全 strategy_type（LLM 可能遗漏）
        if not cand.get("strategy_type"):
            cand["strategy_type"] = "dsl_rule"
        # 补全 dsl.version
        if not dsl.get("version"):
            dsl["version"] = "1.0"
        if not dsl.get("timeframe"):
            dsl["timeframe"] = "daily"
    return True


_VALIDATORS: dict[str, Callable[[dict[str, Any]], bool]] = {
    "event_recognition": _validate_event_recognition,
    "theme_propagation": _validate_theme_propagation,
    "exposure_mapping": _validate_exposure_mapping,
    "market_confirmation": _validate_market_confirmation,
    "strategy_generation": _validate_strategy_generation,
}


# ---------------------------------------------------------------------------
# Fallback functions — 调用现有规则引擎
# ---------------------------------------------------------------------------

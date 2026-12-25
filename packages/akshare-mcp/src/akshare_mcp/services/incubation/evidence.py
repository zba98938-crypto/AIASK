"""Persist signal evidence with the regime and trade-step lineage in force at execution."""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timezone
from typing import Optional

from . import signals as _signals
from .signals import _infer_symbol_regime
from .support import _get_async_db_method

logger = logging.getLogger(__name__)


def _per_symbol_regime_enabled() -> bool:
    """P0-3: 是否对信号标的逐股推断 trend_regime / vol_regime。

    默认 OFF：保持历史行为（trend/vol 维度恒 "unknown"，仅 sentiment 由 fear_greed 推断）。
    ON：按标的最新 K 线推断 trend（MA20 斜率 + 20 日动量）与 vol（20 日已实现波动率分位）。
    """
    raw = os.getenv("STRATEGY_FACTORY_PER_SYMBOL_REGIME_ENABLED")
    if raw is None:
        return False
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


async def _infer_symbol_regime_from_db(db, code: str) -> dict:
    """P0-3: 取标的最新 K 线并推断 trend/vol regime。任何异常都回退 unknown（不阻断）。"""
    labels = {"trend_regime": "unknown", "vol_regime": "unknown"}
    if not code:
        return labels
    try:
        get_klines = getattr(db, "get_klines", None)
        if get_klines is None:
            return labels
        klines = await get_klines(code, limit=60)
        if not klines:
            return labels
        # 统一为时间升序的收盘价序列
        rows = list(klines)
        try:
            dates = [str((row or {}).get("date") or "") for row in rows]
            # Duplicate/missing dates cannot define a total order. Preserve
            # the provider's sequence in that case instead of grouping equal
            # calendar labels and corrupting the price path.
            if all(dates) and len(set(dates)) == len(dates):
                rows.sort(key=lambda row: str((row or {}).get("date") or ""))
        except Exception as _swallowed:
            logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            pass
        closes = [
            (r or {}).get("close")
            for r in rows
            if isinstance(r, dict) and (r or {}).get("close") is not None
        ]
        return _infer_symbol_regime(closes)
    except Exception:
        return labels


def _resolve_signal_regime(strategy: dict, regime: Optional[dict]) -> dict:
    """INVERT-DESIGN P1 改动D：解析信号当日市场状态标签。

    优先用显式传入的 regime；否则从策略快照的 fear_greed 推断 sentiment_regime。
    trend_regime / vol_regime 由调用方（_persist_signal_evidence，持有 db+code）逐标的推断后经
    regime 传入；未传入时缺省为 unknown。任何异常都不阻断信号落库。
    """
    return _signals.resolve_signal_regime(strategy, regime, logger=logger)


async def persist_signal_evidence(
    db,
    strategy: dict,
    *,
    build_records,
    signal_id: str,
    position_id: str,
    account_id: str,
    signal_date: date,
    code: str,
    regime: Optional[dict] = None,
) -> None:
    save_method = _get_async_db_method(db, "save_strategy_signal_evidence")
    if save_method is None:
        return
    # regime 缺省时由 _resolve_signal_regime 兜底（各维度 unknown），不阻断主流程。
    # P0-3: toggle ON 时，对信号标的逐股推断 trend/vol regime，合并进显式 regime（不覆盖已传入的非空值）。
    effective_regime = dict(regime or {})
    if _per_symbol_regime_enabled():
        inferred = await _infer_symbol_regime_from_db(db, code)
        for dim in ("trend_regime", "vol_regime"):
            existing = str(effective_regime.get(dim) or "").strip().lower()
            if existing in ("", "unknown") and inferred.get(dim) not in (None, "unknown"):
                effective_regime[dim] = inferred[dim]
    regime_labels = _resolve_signal_regime(strategy, effective_regime)
    for evidence in build_records(
        strategy,
        signal_id=signal_id,
        position_id=position_id,
        account_id=account_id,
        signal_date=signal_date,
        code=code,
        regime=regime_labels,
    ):
        try:
            await save_method(
                {
                    "id": evidence.get("id") or f"{signal_id}:{evidence.get('evidence_id')}",
                    "signal_id": signal_id,
                    "strategy_id": strategy.get("id"),
                    "signal_date": signal_date,
                    "signal_ts": evidence.get("signal_ts"),
                    "code": code,
                    "candidate_artifact_id": evidence.get("candidate_artifact_id"),
                    "experiment_id": evidence.get("experiment_id"),
                    "evidence_id": evidence.get("evidence_id"),
                    "applied_claim_id": evidence.get("applied_claim_id"),
                    "applied_trade_step_id": evidence.get("applied_trade_step_id"),
                    "source_type": evidence.get("source_type") or evidence.get("evidence_type"),
                    "direction": evidence.get("direction"),
                    "horizon_days": evidence.get("horizon_days"),
                    "raw_confidence": evidence.get("raw_confidence"),
                    "calibrated_confidence": evidence.get("calibrated_confidence"),
                    "proxy_only": evidence.get("proxy_only"),
                    "doc_uid": evidence.get("doc_uid"),
                    "headline_label_id": evidence.get("headline_label_id"),
                    # 改动D：regime 标签随 payload(JSON) 落库，避免依赖表新增列；
                    # ForwardVerifier 从 evidence_payload 读取分 regime 聚合。
                    "payload": evidence.get("evidence_payload") or evidence,
                }
            )
        except Exception as exc:
            logger.warning(
                "StrategyIncubationService: save signal evidence failed for %s/%s: %s",
                strategy.get("id"),
                signal_id,
                exc,
            )


async def persist_runtime_signal_evidence(
    db,
    strategy: dict,
    *,
    lineage_for,
    signal_id: str,
    position_id: str,
    account_id: str,
    signal_date: date,
    code: str,
    reason: str,
) -> None:
    save_method = _get_async_db_method(db, "save_strategy_signal_evidence")
    if save_method is None:
        return
    payload = dict(strategy or {})
    params = dict(payload.get("params") or {})
    lineage = lineage_for(payload, reason)
    candidate_artifact_id = str(
        payload.get("candidate_artifact_id")
        or payload.get("source_candidate_artifact_id")
        or params.get("source_candidate_artifact_id")
        or payload.get("hypothesis_artifact_id")
        or params.get("hypothesis_artifact_id")
        or ""
    ).strip() or None
    experiment_id = str(payload.get("experiment_id") or params.get("experiment_id") or "").strip() or None
    evidence_id = f"runtime_action:{str(lineage.get('runtime_action_reason') or reason).strip().lower()}"
    runtime_payload = {
        "strategy_id": payload.get("id"),
        "signal_id": signal_id,
        "position_id": position_id,
        "account_id": account_id,
        "signal_date": str(signal_date),
        "code": code,
        "raw_reason": reason,
        "runtime_action_reason": lineage.get("runtime_action_reason"),
        "runtime_action_source": lineage.get("runtime_action_source"),
        "applied_claim_id": lineage.get("applied_claim_id"),
        "applied_trade_step_id": lineage.get("applied_trade_step_id"),
        "lineage_status": lineage.get("lineage_status"),
        "trade_step_candidates": lineage.get("trade_step_candidates") or [],
        "claim_candidates": lineage.get("claim_candidates") or [],
    }
    try:
        await save_method(
            {
                "id": (
                    f"{signal_id}:{evidence_id}:"
                    f"{str(lineage.get('applied_claim_id') or 'unclaimed').strip()}:"
                    f"{str(lineage.get('applied_trade_step_id') or 'unmapped_step').strip()}"
                ),
                "signal_id": signal_id,
                "strategy_id": payload.get("id"),
                "signal_date": signal_date,
                "signal_ts": datetime.combine(signal_date, datetime.min.time(), tzinfo=timezone.utc),
                "code": code,
                "candidate_artifact_id": candidate_artifact_id,
                "experiment_id": experiment_id,
                "evidence_id": evidence_id,
                "applied_claim_id": lineage.get("applied_claim_id"),
                "applied_trade_step_id": lineage.get("applied_trade_step_id"),
                "source_type": "runtime_playbook",
                "direction": "down",
                "runtime_action_reason": lineage.get("runtime_action_reason"),
                "runtime_action_source": lineage.get("runtime_action_source"),
                "payload": runtime_payload,
            }
        )
    except Exception as exc:
        logger.warning(
            "StrategyIncubationService: save runtime signal evidence failed for %s/%s: %s",
            payload.get("id"),
            signal_id,
            exc,
        )

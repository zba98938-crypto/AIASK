"""策略模拟盘孵化：账户绑定、信号下发、指标沉淀。"""


from __future__ import annotations

import inspect
import json
import logging
import os
from datetime import date, datetime, timezone
from typing import Optional
from uuid import NAMESPACE_URL, uuid4, uuid5

from strategy_factory.api.semantic_contract import build_signal_evidence_records
from aiask_quant_core.incubation_stages import normalize_incubation_stage

from aiask_quant_core.storage.trade_audit_writer import record_trade_fill_from_order_and_trade

from . import _incubation_metrics as _metrics
from . import _incubation_replay as _replay
from . import _incubation_settlement as _settlement
from . import _incubation_signals as _signals
from ._incubation_signals import (
    _as_dict,
    _dedup_strings,
    _infer_symbol_regime,
    _runtime_execution_guard,
    _runtime_playbook_for_strategy,
)

logger = logging.getLogger(__name__)


def _safe_rules_dict(value) -> dict:
    """将 risk_rules 字段安全地转换为 dict，防止反复 json.dumps 造成多层嵌套。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation.py:32: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            pass
    return {}

DEFAULT_INCUBATION_CAPITAL = 100000.0
DEFAULT_INCUBATION_RULES = {
    'max_position_pct': 25.0,
    'max_drawdown_pct': 18.0,
    'stop_loss_pct': 8.0,
}


def _safe_float(value, default: float = 0.0) -> float:
    try:
        if value is None:
            return float(default)
        return float(value)
    except Exception:
        return float(default)


def _safe_int(value, default: int = 0) -> int:
    try:
        if value is None:
            return int(default)
        return int(float(value))
    except Exception:
        return int(default)


# Paper execution: a signal confirmed at the close of session S executes at the
# open of the first bar after S (the backtest's next_open policy). On 2026-10-20
# settlement used "the close on or before S, else the order's own price", so 241
# 000002 positions opened at 10-16's close of 3.66.
PENDING_MARKET_DATA = 'pending_market_data'
EXECUTION_WINDOW_MISSED = 'execution_window_missed'
_SESSION_OPEN_UTC = datetime.min.time().replace(hour=1, minute=30)  # 09:30 Asia/Shanghai


def _max_execution_lag_sessions() -> int:
    """Sessions an order may trail the settlement session before it expires.

    The default of 1 tolerates one missed evening run. Longer gaps mean the
    system was not trading; filling then would invent an execution.
    """
    return max(0, _safe_int(os.getenv('INCUBATION_MAX_EXECUTION_LAG_SESSIONS'), 1))


def _bar_day(bar: dict) -> Optional[date]:
    raw = (bar or {}).get('date') or (bar or {}).get('trade_date') or (bar or {}).get('time')
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw or '')[:10])
    except ValueError:
        return None


def _tradable_bar(bar: dict) -> bool:
    """A bar someone could have traded on: a positive open, and volume when the row carries it.

    Suspended days can appear as zero-volume rows that repeat the last close.
    """
    if _safe_float((bar or {}).get('open'), 0.0) <= 0:
        return False
    volume = (bar or {}).get('volume')
    return volume is None or _safe_float(volume, 0.0) > 0


def _as_day(value) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or '')[:10])
    except ValueError:
        return None


def _strategy_account_risk_rules(strategy: dict) -> dict:
    return _signals.strategy_account_risk_rules(
        strategy,
        playbook_for_strategy=_runtime_playbook_for_strategy,
        safe_float=_safe_float,
        safe_rules_dict=_safe_rules_dict,
        default_rules=DEFAULT_INCUBATION_RULES,
    )


def _parse_datetime(value) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation.py:200: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_async_db_method(db, name: str):
    """Only treat explicitly provided async methods as adapter overrides.

    ``MagicMock``/``Mock`` synthesizes arbitrary attributes on access, so
    ``hasattr`` is too permissive here and can leak un-awaited child mocks
    into fallback branches during tests.
    """
    method = getattr(db, name, None)
    if method is None or not callable(method):
        return None
    if inspect.iscoroutinefunction(method):
        return method
    if hasattr(method, "await_count"):
        return method
    return None


def _get_db_acquire(db):
    """Return a real acquire() hook, not a lazily synthesized mock child."""
    acquire = getattr(db, "acquire", None)
    if not callable(acquire):
        return None

    raw = getattr(db, "raw", None)
    target = getattr(raw, "acquire", None) if raw is not None else acquire
    if target is None or not callable(target):
        return None
    if type(target).__module__.startswith("unittest.mock"):
        return None
    return acquire


def _build_signal_id(strategy_id: str, signal: dict, signal_date: date, code: str, direction: str) -> str:
    explicit = str(signal.get("signal_id") or signal.get("id") or "").strip()
    if explicit:
        return explicit
    seed = f"{strategy_id}:{signal_date}:{code}:{direction}"
    return f"sig_{uuid5(NAMESPACE_URL, seed).hex[:16]}"


def _build_position_id(strategy_id: str, account_id: str, code: str, signal_id: str) -> str:
    seed = f"{strategy_id}:{account_id}:{code}:{signal_id}:{uuid4().hex}"
    return f"pos_{uuid5(NAMESPACE_URL, seed).hex[:16]}"


def _resolve_strategy_target_codes(strategy: dict) -> set[str]:
    return _signals.resolve_strategy_target_codes(strategy, logger=logger)


def _runtime_action_lineage(strategy: dict, reason: str) -> dict:
    return _signals.runtime_action_lineage(
        strategy,
        reason,
        playbook_for_strategy=_runtime_playbook_for_strategy,
        as_dict=_as_dict,
        dedup_strings=_dedup_strings,
    )


async def _find_open_trade_position(db, strategy_id: str, account_id: str, code: str) -> Optional[dict]:
    list_positions_method = _get_async_db_method(db, "list_strategy_trade_positions")
    if list_positions_method is None:
        return None
    rows = await list_positions_method(strategy_id=strategy_id, account_id=account_id, code=code, limit=20)
    for row in list(rows or []):
        status = str((row or {}).get("status") or "").strip().lower()
        if status in {"pending_entry", "open"}:
            return dict(row)
    return None


async def _save_trade_position_seed(db, payload: dict) -> Optional[dict]:
    save_method = _get_async_db_method(db, "save_strategy_trade_position")
    if save_method is None:
        return None
    return await save_method(payload)


async def _record_trade_audit_fill(db, order: dict, trade: dict) -> Optional[dict]:
    return await record_trade_fill_from_order_and_trade(
        db,
        order,
        trade,
        source="incubation_settlement",
    )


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
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation.py:599: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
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


async def _persist_signal_evidence(
    db,
    strategy: dict,
    *,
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
    for evidence in build_signal_evidence_records(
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


async def _persist_runtime_signal_evidence(
    db,
    strategy: dict,
    *,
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
    lineage = _runtime_action_lineage(payload, reason)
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


class StrategyIncubationService:
    async def _get_strategy_account(self, db, strategy_id: str) -> Optional[dict]:
        method = _get_async_db_method(db, 'get_paper_account_by_strategy')
        if method is not None:
            return await method(strategy_id)
        acquire = _get_db_acquire(db)
        if acquire is None:
            return None
        async with acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM paper_accounts WHERE strategy_id=$1 ORDER BY created_at LIMIT 1",
                strategy_id,
            )
        return dict(row) if row else None

    async def _save_strategy_account(self, db, account: dict) -> dict:
        method = _get_async_db_method(db, 'save_paper_account')
        if method is not None:
            return await method(account)
        acquire = _get_db_acquire(db)
        if acquire is None:
            return dict(account)
        async with acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO paper_accounts
                    (id, user_id, name, initial_capital, current_capital, total_value, risk_rules,
                     strategy_id, account_type, incubation_stage, promotion_candidate, status, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, CURRENT_TIMESTAMP)
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    risk_rules = EXCLUDED.risk_rules,
                    strategy_id = EXCLUDED.strategy_id,
                    account_type = EXCLUDED.account_type,
                    incubation_stage = EXCLUDED.incubation_stage,
                    promotion_candidate = EXCLUDED.promotion_candidate,
                    status = EXCLUDED.status,
                    total_value = EXCLUDED.total_value,
                    current_capital = EXCLUDED.current_capital
                RETURNING *
                """,
                account['id'],
                account.get('user_id') or 'strategy_factory',
                account['name'],
                _safe_float(account.get('initial_capital'), DEFAULT_INCUBATION_CAPITAL),
                _safe_float(
                    account.get('current_capital')
                    if account.get('current_capital') is not None
                    else account.get('initial_capital'),
                    DEFAULT_INCUBATION_CAPITAL,
                ),
                _safe_float(
                    account.get('total_value')
                    if account.get('total_value') is not None
                    else account.get('initial_capital'),
                    DEFAULT_INCUBATION_CAPITAL,
                ),
                json.dumps(_safe_rules_dict(account.get('risk_rules')) or DEFAULT_INCUBATION_RULES),
                account.get('strategy_id'),
                account.get('account_type') or 'incubation',
                account.get('incubation_stage') or 'warmup',
                bool(account.get('promotion_candidate')),
                account.get('status') or 'active',
            )
        return dict(row)

    async def _record_domain_event(self, db, strategy_id: Optional[str], event_type: str, payload: dict, *, source: str = 'incubation', severity: str = 'info', correlation_id: Optional[str] = None):
        method = _get_async_db_method(db, 'save_strategy_domain_event')
        if method is not None:
            await method({
                'strategy_id': strategy_id,
                'aggregate_type': 'strategy',
                'aggregate_id': strategy_id,
                'event_type': event_type,
                'source': source,
                'severity': severity,
                'correlation_id': correlation_id,
                'payload': payload,
            })

    async def ensure_account(self, db, strategy: dict, stage: str = 'warmup', source_run_id: Optional[str] = None) -> dict:
        strategy_id = strategy['id']
        stage = normalize_incubation_stage(stage)
        trace_metadata = dict(strategy.get('_closure_trace') or {})
        binding_method = _get_async_db_method(db, 'get_strategy_incubation_account')
        binding = await binding_method(strategy_id) if binding_method is not None else None
        account = None
        created = False
        # 2026-05-28: 防 stage 降级 — 如果已存在 binding 且新 stage='warmup'(默认值,
        # 通常来自 SignalTracker.process_strategies 或 IncubationIntake 的兜底调用),
        # 保留已有 stage 而不是覆盖。stage 升级方向为:
        #   warmup → paper → candidate → listed → promoted
        # 严格只允许向更高 stage 升级,默认 warmup 不能降级 paper/candidate。
        _STAGE_RANK = {
            'diagnostic': 0,
            'warmup': 0,
            'paper': 1,
            'candidate': 2,
            'listed': 3,
            'failed': 4,
            'retired': 4,
        }
        existing_stage = None
        if binding:
            existing_raw_stage = str(dict(binding).get('stage') or '').strip().lower()
            existing_stage = normalize_incubation_stage(existing_raw_stage) if existing_raw_stage else None
            if existing_stage and existing_stage != stage:
                if _STAGE_RANK.get(existing_stage, 0) > _STAGE_RANK.get(stage, 0):
                    # 新 stage 比已有的低,保留已有的(避免被降级覆盖)
                    stage = existing_stage
        if binding:
            account = await self._get_strategy_account(db, strategy_id)
        if not account:
            account = await self._get_strategy_account(db, strategy_id)
        if not account:
            account = await self._save_strategy_account(db, {
                'id': f'inc_{uuid4().hex[:8]}',
                'user_id': 'strategy_factory',
                'name': f"孵化_{str(strategy.get('name') or strategy_id)[:24]}",
                'initial_capital': DEFAULT_INCUBATION_CAPITAL,
                'current_capital': DEFAULT_INCUBATION_CAPITAL,
                'total_value': DEFAULT_INCUBATION_CAPITAL,
                'risk_rules': _strategy_account_risk_rules(strategy),
                'strategy_id': strategy_id,
                'account_type': 'incubation',
                'incubation_stage': stage,
                'promotion_candidate': False,
                'status': 'active',
            })
            created = True

        # 仅当账户新建或 stage 实际发生跃迁时才发 account_bound 事件。
        # 历史问题:每轮孵化对所有已绑定账户重复发 account_bound(created=False 且 stage 未变),
        # 使 strategy_domain_events 表里该事件膨胀到 86 万行(13406 账户 × ~64 轮),
        # 绝大多数是无变化的重复噪声。幂等 re-bind 不应留痕。
        stage_changed = bool(existing_stage) and existing_stage != stage
        emit_bound_event = created or stage_changed

        bind = await db.save_strategy_incubation_account(
            strategy_id,
            account['id'],
            stage=stage,
            status='active',
            source_run_id=source_run_id,
            metadata={
                'strategy_name': strategy.get('name'),
                'strategy_type': strategy.get('strategy_type'),
                **trace_metadata,
            },
        )
        if emit_bound_event:
            await self._record_domain_event(
                db,
                strategy_id,
                'incubation.account_bound',
                {
                    'account_id': account['id'],
                    'stage': stage,
                    'created': created,
                    'stage_changed': stage_changed,
                    'previous_stage': existing_stage,
                    'source_run_id': source_run_id,
                    'trace': trace_metadata,
                },
                correlation_id=trace_metadata.get('correlation_id') or source_run_id,
            )
        return {'created': created, 'account': account, 'binding': bind}

    async def _latest_price(self, db, code: str) -> Optional[float]:
        try:
            klines = await db.get_klines(code, limit=1)
            if klines:
                return float(klines[-1].get('close') or 0) or None
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation.py:958: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None
        return None

    async def _price_on_or_before(self, db, code: str, as_of_date: Optional[date] = None) -> Optional[float]:
        code_token = str(code or '').strip()
        if not code_token:
            return None
        if as_of_date is None:
            return await self._latest_price(db, code_token)
        if hasattr(db, 'get_klines'):
            try:
                klines = await db.get_klines(
                    code_token,
                    end_date=str(as_of_date),
                    limit=1,
                )
                if klines:
                    return float((klines[-1] or {}).get('close') or 0.0) or None
            except Exception as _swallowed:
                logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation.py:975: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        # No fallback to the newest bar: it may lie after as_of_date, and a
        # decision dated as_of_date must not see it.
        return None

    async def _bars_between(self, db, code: str, first_day: date, last_day: date) -> Optional[list[dict]]:
        """Daily bars with first_day <= day <= last_day, ascending, one per day. None if unreadable."""
        return await _settlement.bars_between(
            db,
            code,
            first_day,
            last_day,
            logger=logger,
            bar_day=_bar_day,
        )

    async def _execution_bar(self, db, code: str, signal_date: date, settle_date: date) -> dict:
        """The first tradable bar E with signal_date < E <= settle_date, and how far E trails settle_date.

        Returns ``status``: ``ok`` (with ``bar``, ``day``, ``lag_sessions``),
        ``no_bar`` or ``unreadable``. Sessions are counted on this code's own
        bars, so days it was suspended do not count as missed.
        """
        return await _settlement.execution_bar(
            self,
            db,
            code,
            signal_date,
            settle_date,
            bar_day=_bar_day,
            tradable_bar=_tradable_bar,
        )

    @staticmethod
    def _sessions_after_execution(
        execution_day: date,
        settle_date: date,
        tradable_bars: list[dict],
    ) -> int:
        """Count this security's tradable bars strictly after E through T.

        Its own bars distinguish a suspended security from an exchange session
        missed by a stopped runner, without depending on strategy-factory's
        private trading-calendar implementation.
        """
        return _settlement.sessions_after_execution(
            execution_day,
            settle_date,
            tradable_bars,
            bar_day=_bar_day,
        )

    async def _mark_on_or_before(self, db, code: str, settle_date: date) -> Optional[tuple[float, date]]:
        """Newest close at or before settle_date, with its day. Never a bar after settle_date."""
        return await _settlement.mark_on_or_before(
            db,
            code,
            settle_date,
            safe_float=_safe_float,
            logger=logger,
            bar_day=_bar_day,
        )

    @staticmethod
    def _session_open_timestamp(trade_date: date) -> datetime:
        """09:30 Asia/Shanghai on trade_date, as the +00:00 timestamp paper_trades already use."""
        return datetime.combine(trade_date, _SESSION_OPEN_UTC, tzinfo=timezone.utc)

    @staticmethod
    def _execution_timestamp(signal_date) -> datetime:
        resolved_date = _as_day(signal_date)
        if resolved_date is None:
            # It used to fall back to date.today(), stamping evidence with the wall clock.
            raise ValueError(f"execution timestamp needs a trading date, got {signal_date!r}")
        return datetime.combine(resolved_date, datetime.min.time(), tzinfo=timezone.utc)

    async def _list_positions(self, db, account_id: str) -> list[dict]:
        return await _settlement.list_positions(db, account_id, get_async_db_method=_get_async_db_method)

    async def _save_position(self, db, position: dict) -> dict:
        return await _settlement.save_position(db, position, get_async_db_method=_get_async_db_method)

    async def _save_trade(self, db, trade: dict) -> dict:
        return await _settlement.save_trade(db, trade, get_async_db_method=_get_async_db_method)

    async def _update_order(self, db, order_id: int, updates: dict) -> Optional[dict]:
        return await _settlement.update_order(db, order_id, updates, get_async_db_method=_get_async_db_method)

    async def _save_nav_snapshot(self, db, account: dict, nav_date: date, cash: float, market_value: float) -> dict:
        return await _settlement.save_nav_snapshot(
            self,
            db,
            account,
            nav_date,
            cash,
            market_value,
            get_async_db_method=_get_async_db_method,
            default_capital=DEFAULT_INCUBATION_CAPITAL,
        )

    async def _list_settleable_orders(
        self,
        db,
        *,
        strategy_id: str,
        account_id: str,
        signal_date: date,
    ) -> list[dict]:
        return await _settlement.list_settleable_orders(
            db,
            strategy_id=strategy_id,
            account_id=account_id,
            signal_date=signal_date,
            logger=logger,
            get_async_db_method=_get_async_db_method,
            get_db_acquire=_get_db_acquire,
        )

    async def _carried_pending_keys(self, db, *, strategy_id: str, account_id: str, signal_date: date) -> set[tuple]:
        """(code, direction) of orders from earlier sessions that have not executed yet.

        Orders now wait at least one session for their execution bar. Without
        this, every run would add another order for a code whose earlier
        order is still waiting.
        """
        return await _settlement.carried_pending_keys(
            self,
            db,
            strategy_id=strategy_id,
            account_id=account_id,
            signal_date=signal_date,
            as_day=_as_day,
        )

    async def settle_orders(self, db, strategy: dict, signal_date: Optional[date] = None) -> dict:
        """Settle pending orders against settlement session T (``signal_date``).

        An order decided at the close of S fills at the open of the first
        tradable bar E with S < E <= T; positions are marked at the newest
        close on or before T. Without such a bar the order stays pending
        (``pending_market_data``). When E trails T by more than
        ``INCUBATION_MAX_EXECUTION_LAG_SESSIONS`` sessions the order expires
        (``execution_window_missed``): the system was not trading then.
        Neither the order's own price nor a bar outside S..T is ever used.
        """
        return await _settlement.settle_orders(
            self,
            db,
            strategy,
            signal_date,
            safe_float=_safe_float,
            default_capital=DEFAULT_INCUBATION_CAPITAL,
            as_day=_as_day,
            pending_market_data=PENDING_MARKET_DATA,
            execution_window_missed=EXECUTION_WINDOW_MISSED,
            max_execution_lag_sessions=_max_execution_lag_sessions,
            record_trade_audit_fill=_record_trade_audit_fill,
            new_uuid=uuid4,
        )

    async def sync_signals_to_orders(self, db, strategy: dict, signal_date: date) -> dict:
        ensure = await self.ensure_account(db, strategy)
        account = ensure['account']
        account_id = account['id']
        runtime_playbook = _runtime_playbook_for_strategy(strategy)
        entry_policy = dict(runtime_playbook.get("entry_policy") or {})
        exit_policy = dict(runtime_playbook.get("exit_policy") or {})
        adverse_move_policy = dict(runtime_playbook.get("adverse_move_policy") or {})
        reentry_policy = dict(runtime_playbook.get("reentry_policy") or {})
        position_policy = dict(runtime_playbook.get("position_policy") or {})
        execution_guard = _runtime_execution_guard(strategy)
        signals = await db.get_signals(strategy['id'], start_date=signal_date, end_date=signal_date, limit=200)
        allowed_codes = _resolve_strategy_target_codes(strategy)
        if allowed_codes:
            signals = [
                item for item in list(signals or [])
                if str((item or {}).get('code') or '').strip() in allowed_codes
            ]
        list_orders_method = _get_async_db_method(db, 'list_strategy_paper_orders')
        if list_orders_method is not None:
            existing_orders = await list_orders_method(strategy['id'], signal_date)
        else:
            async with db.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM paper_orders WHERE strategy_id=$1 AND signal_date=$2",
                    strategy['id'], signal_date,
                )
            existing_orders = [dict(row) for row in rows]
        existing_keys = {(row.get('code'), row.get('direction')) for row in existing_orders}
        carried_pending_keys = await self._carried_pending_keys(
            db, strategy_id=strategy['id'], account_id=account_id, signal_date=signal_date,
        )
        existing_keys |= carried_pending_keys
        created = []
        skipped = 0
        skip_reason_counts: dict[str, int] = {}
        blocked_by_execution_guard = 0
        capital_scaled_for_min_lot = False
        capital_scale_events: list[dict] = []
        min_lot_capital_scale_enabled = str(
            os.getenv("INCUBATION_PAPER_MIN_LOT_CAPITAL_SCALE_ENABLED", "1")
        ).strip().lower() in {"1", "true", "yes", "on"}

        def _skip(reason: str) -> None:
            nonlocal skipped
            skipped += 1
            token = str(reason or "unknown").strip() or "unknown"
            skip_reason_counts[token] = int(skip_reason_counts.get(token) or 0) + 1

        initial_capital = _safe_float(account.get('initial_capital'), DEFAULT_INCUBATION_CAPITAL)
        current_capital = _safe_float(
            account.get('current_capital') if account.get('current_capital') is not None else initial_capital,
            DEFAULT_INCUBATION_CAPITAL,
        )
        total_value = _safe_float(
            account.get('total_value') if account.get('total_value') is not None else current_capital,
            DEFAULT_INCUBATION_CAPITAL,
        )
        base_budget_pct = max(0.01, _safe_float(position_policy.get("base_budget_pct"), 0.12))
        max_position_pct = max(0.02, _safe_float(position_policy.get("max_position_pct"), 0.25))
        max_concurrent_positions = max(1, _safe_int(position_policy.get("max_concurrent_positions"), 2))
        order_style = str(entry_policy.get("order_style") or "limit").strip().lower() or "limit"
        max_slippage_bps = max(0.0, _safe_float(entry_policy.get("max_slippage_bps"), 0.0))
        cooldown_days = max(0, _safe_int(reentry_policy.get("cooldown_days"), 0))
        initial_stop_loss_pct = max(0.0, _safe_float(exit_policy.get("initial_stop_loss_pct"), 0.0))
        time_stop_days = max(0, _safe_int(exit_policy.get("time_stop_days"), 0))
        loss_bands = sorted(
            [
                dict(item or {})
                for item in list(adverse_move_policy.get("loss_bands") or [])
                if _safe_float((item or {}).get("threshold_pct") or (item or {}).get("loss_pct"), 0.0) > 0
            ],
            key=lambda item: _safe_float(item.get("threshold_pct") or item.get("loss_pct"), 0.0),
        )

        positions = {
            str(item.get('stock_code') or '').strip(): dict(item)
            for item in await self._list_positions(db, account_id)
            if int(item.get('quantity') or 0) > 0
        }
        list_trade_positions = _get_async_db_method(db, "list_strategy_trade_positions")
        trade_positions = (
            await list_trade_positions(strategy_id=strategy['id'], account_id=account_id, limit=200)
            if list_trade_positions is not None
            else []
        )
        open_trade_positions: dict[str, dict] = {}
        latest_closed_by_code: dict[str, dict] = {}
        for row in list(trade_positions or []):
            item = dict(row or {})
            code = str(item.get("code") or "").strip()
            status = str(item.get("status") or "").strip().lower()
            if not code:
                continue
            if status in {"pending_entry", "open"}:
                open_trade_positions[code] = item
            elif status == "closed":
                latest_closed_by_code[code] = item

        paper_order_history: list[dict] = []
        if list_orders_method is not None:
            try:
                paper_order_history = list(await list_orders_method(strategy['id'], None, limit=1) or [])
            except TypeError:
                try:
                    paper_order_history = list(await list_orders_method(strategy['id'], None) or [])
                except TypeError:
                    paper_order_history = []
        else:
            acquire = _get_db_acquire(db)
            if acquire is not None:
                async with acquire() as conn:
                    rows = await conn.fetch(
                        "SELECT * FROM paper_orders WHERE strategy_id=$1 LIMIT 1",
                        strategy['id'],
                    )
                paper_order_history = [dict(row) for row in rows]

        paper_trade_history: list[dict] = []
        list_trade_history_method = _get_async_db_method(db, "list_strategy_paper_trades")
        if list_trade_history_method is not None:
            try:
                paper_trade_history = list(
                    await list_trade_history_method(strategy['id'], account_id=account_id, limit=1) or []
                )
            except TypeError:
                try:
                    paper_trade_history = list(await list_trade_history_method(strategy['id'], account_id, 1) or [])
                except TypeError:
                    try:
                        paper_trade_history = list(await list_trade_history_method(strategy['id']) or [])
                    except TypeError:
                        paper_trade_history = []
        else:
            acquire = _get_db_acquire(db)
            if acquire is not None:
                async with acquire() as conn:
                    rows = await conn.fetch(
                        "SELECT * FROM paper_trades WHERE strategy_id=$1 LIMIT 1",
                        strategy['id'],
                    )
                paper_trade_history = [dict(row) for row in rows]

        account_has_paper_history = bool(
            paper_order_history
            or paper_trade_history
            or positions
            or trade_positions
        )

        active_position_codes = set(positions.keys()) | set(open_trade_positions.keys())
        current_open_slots = len(active_position_codes)

        async def _persist_order(
            *,
            code: str,
            direction: str,
            shares: int,
            price: float,
            source: str,
            signal_id: str,
            position_id: str,
            reason: Optional[str] = None,
        ) -> Optional[dict]:
            if shares <= 0:
                return None
            order = {
                'account_id': account_id,
                'strategy_id': strategy['id'],
                'signal_date': signal_date,
                'source': source,
                'code': code,
                'direction': direction,
                'shares': shares,
                'price': round(float(price), 4),
                'order_type': order_style if direction == 'buy' else 'marketable_limit',
                'status': 'pending',
                'signal_id': signal_id,
                'position_id': position_id,
            }
            if reason:
                order['reason'] = reason
            save_order_method = _get_async_db_method(db, 'save_paper_order')
            if save_order_method is not None:
                return await save_order_method(order)
            async with db.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO paper_orders
                        (account_id, strategy_id, signal_date, source, code, direction, shares, price,
                         order_type, status, signal_id, position_id, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    RETURNING *
                    """,
                    account_id,
                    strategy['id'],
                    signal_date,
                    source,
                    code,
                    direction,
                    shares,
                    round(float(price), 4),
                    order.get('order_type') or 'limit',
                    'pending',
                    signal_id,
                    position_id,
                )
            return dict(row)

        def _order_price(base_price: float, direction: str) -> float:
            if order_style != "marketable_limit" or max_slippage_bps <= 0:
                return round(float(base_price), 4)
            multiplier = 1.0 + (max_slippage_bps / 10000.0)
            if direction == 'sell':
                multiplier = max(0.0, 1.0 - (max_slippage_bps / 10000.0))
            return round(float(base_price) * multiplier, 4)

        def _cooldown_active(code: str) -> bool:
            if cooldown_days <= 0:
                return False
            latest_closed = dict(latest_closed_by_code.get(code) or {})
            closed_at = _parse_datetime(latest_closed.get("closed_at") or latest_closed.get("exit_ts"))
            if closed_at is None:
                return False
            reference = datetime.combine(signal_date, datetime.min.time(), tzinfo=timezone.utc)
            return (reference - closed_at).days < cooldown_days

        async def _maybe_scale_empty_account_for_min_lot(
            *,
            code: str,
            price: float,
            min_lot_cost: float,
            max_affordable_budget: float,
        ) -> bool:
            nonlocal account, initial_capital, current_capital, total_value, capital_scaled_for_min_lot
            if min_lot_cost <= 0 or max_position_pct <= 0:
                return False
            if min_lot_cost <= max_affordable_budget:
                return False
            if not min_lot_capital_scale_enabled:
                return False
            if account_has_paper_history or created:
                return False

            previous_capital = {
                "initial_capital": round(float(initial_capital), 4),
                "current_capital": round(float(current_capital), 4),
                "total_value": round(float(total_value), 4),
            }
            required_total_for_position_cap = float(min_lot_cost) / max(float(max_position_pct), 1e-6)
            required_cash_for_order = float(min_lot_cost) * 1.002
            scaled_capital = round(
                max(
                    DEFAULT_INCUBATION_CAPITAL,
                    float(initial_capital),
                    float(current_capital),
                    float(total_value),
                    required_total_for_position_cap,
                    required_cash_for_order,
                ),
                4,
            )
            if scaled_capital <= max(float(initial_capital), float(current_capital), float(total_value)) + 0.01:
                return False

            updated_account = dict(account or {})
            updated_account["initial_capital"] = scaled_capital
            updated_account["current_capital"] = scaled_capital
            updated_account["total_value"] = scaled_capital
            account = await self._save_strategy_account(db, updated_account)
            initial_capital = _safe_float(account.get("initial_capital"), scaled_capital)
            current_capital = _safe_float(account.get("current_capital"), scaled_capital)
            total_value = _safe_float(account.get("total_value"), scaled_capital)
            capital_scaled_for_min_lot = True
            event_payload = {
                "account_id": account_id,
                "signal_date": str(signal_date),
                "code": code,
                "price": round(float(price), 4),
                "min_lot_cost": round(float(min_lot_cost), 4),
                "max_position_pct": round(float(max_position_pct), 6),
                "previous_capital": previous_capital,
                "scaled_capital": {
                    "initial_capital": round(float(initial_capital), 4),
                    "current_capital": round(float(current_capital), 4),
                    "total_value": round(float(total_value), 4),
                },
                "reason": "empty_paper_account_min_lot_affordability",
            }
            capital_scale_events.append(event_payload)
            await self._record_domain_event(
                db,
                strategy['id'],
                'incubation.paper_account_capital_scaled',
                event_payload,
                correlation_id=str(signal_date),
            )
            return True

        async def _maybe_seed_position(
            *,
            code: str,
            direction: str,
            signal_id: str,
            position_id: str,
            saved_order: dict,
        ) -> None:
            bound_position = open_trade_positions.get(code) if direction == 'sell' else {}
            await _save_trade_position_seed(
                db,
                {
                    'position_id': position_id,
                    'strategy_id': strategy['id'],
                    'account_id': account_id,
                    'signal_id': signal_id,
                    'code': code,
                    'direction': 'long',
                    'status': 'pending_exit' if direction == 'sell' else 'pending_entry',
                    'entry_order_id': str(saved_order.get('id')) if direction == 'buy' else (bound_position or {}).get('entry_order_id'),
                    'exit_order_id': str(saved_order.get('id')) if direction == 'sell' else (bound_position or {}).get('exit_order_id'),
                    'opened_at': (bound_position or {}).get('opened_at'),
                    'last_trade_time': (bound_position or {}).get('last_trade_time'),
                },
            )

        for code, position in list(positions.items()):
            if (code, 'sell') in existing_keys:
                continue
            shares = int(position.get('quantity') or 0)
            if shares <= 0:
                continue
            latest_price = await self._price_on_or_before(db, code, signal_date)
            if latest_price is None or latest_price <= 0:
                continue
            entry_price = _safe_float(position.get('cost_price'), 0.0)
            pnl_ratio = (latest_price / entry_price - 1.0) if entry_price > 0 else 0.0
            open_position = dict(open_trade_positions.get(code) or {})
            prior_exit_shares = int(open_position.get("exit_shares") or 0)
            reason = None
            exit_shares = shares
            if initial_stop_loss_pct > 0 and pnl_ratio <= -initial_stop_loss_pct:
                reason = 'runtime_playbook_stop_loss'
            elif time_stop_days > 0:
                opened_at = _parse_datetime(open_position.get('opened_at') or open_position.get('entry_ts'))
                reference = datetime.combine(signal_date, datetime.min.time(), tzinfo=timezone.utc)
                if opened_at is not None and (reference - opened_at).days >= time_stop_days:
                    reason = 'runtime_playbook_time_stop'
            if reason is None:
                for band in loss_bands:
                    threshold = abs(_safe_float(band.get("threshold_pct") or band.get("loss_pct"), 0.0))
                    action = str(band.get("action") or "").strip().lower()
                    if threshold <= 0 or action in {"", "hold"} or pnl_ratio > -threshold:
                        continue
                    if action == 'reduce':
                        if prior_exit_shares > 0:
                            continue
                        reduced = int((shares * 0.5) / 100) * 100
                        exit_shares = reduced if reduced >= 100 else shares
                    else:
                        exit_shares = shares
                    reason = f"runtime_playbook_{str(band.get('label') or action).strip().lower()}"
                    break
            if not reason:
                continue
            signal_id = _build_signal_id(strategy['id'], {'reason': reason}, signal_date, code, 'sell')
            position_id = str((open_position or {}).get('position_id') or _build_position_id(strategy['id'], account_id, code, signal_id))
            saved_order = await _persist_order(
                code=code,
                direction='sell',
                shares=exit_shares,
                price=_order_price(latest_price, 'sell'),
                source='runtime_playbook',
                signal_id=signal_id,
                position_id=position_id,
                reason=reason,
            )
            if saved_order is None:
                _skip("order_persist_failed")
                continue
            created.append(saved_order)
            await _persist_runtime_signal_evidence(
                db,
                strategy,
                signal_id=signal_id,
                position_id=position_id,
                account_id=account_id,
                signal_date=signal_date,
                code=code,
                reason=reason,
            )
            await _maybe_seed_position(
                code=code,
                direction='sell',
                signal_id=signal_id,
                position_id=position_id,
                saved_order=saved_order,
            )
            existing_keys.add((code, 'sell'))

        for signal in signals:
            metadata = signal.get("signal_metadata") or {}
            provenance = signal.get("signal_source_kind") or (metadata.get("signal_source_kind") if isinstance(metadata, dict) else None)
            if (provenance in {"manual", "reconstructed", "proxy"}
                    or str(signal.get("action_source") or "").startswith("free_data_")
                    or (provenance != "native" and (strategy.get("status") in {"incubating", "listed"}
                        or strategy.get("submission_lane") == "formal_incubation"))):
                _skip("non_native_signal")
                continue
            code = str(signal.get('code') or '').strip()
            latest_signal = int(signal.get('signal') or 0)
            if not code or latest_signal == 0:
                continue
            direction = 'buy' if latest_signal > 0 else 'sell'
            entry_is_observe_paper = False
            if direction == 'buy' and not execution_guard.get("allow_signal_entries"):
                # observe 诊断纸面交易:允许 observe 样本下零资本诊断单以积累前向证据,
                # 打破"无证据→不能formal、不能交易→无证据"死锁。结构损坏样本仍被 guard 拦。
                if execution_guard.get("allow_observe_paper_entries"):
                    entry_is_observe_paper = True
                else:
                    blocked_by_execution_guard += 1
                    _skip("execution_guard_blocked")
                    continue
            if (code, direction) in carried_pending_keys:
                _skip("order_already_pending")
                continue
            if (code, direction) in existing_keys:
                _skip("duplicate_order")
                continue
            price = await self._price_on_or_before(db, code, signal_date)
            if price is None or price <= 0:
                _skip("price_missing")
                continue
            if direction == 'buy':
                if code in active_position_codes:
                    _skip("active_position_exists")
                    continue
                if _cooldown_active(code):
                    _skip("cooldown_active")
                    continue
                if current_open_slots >= max_concurrent_positions:
                    _skip("max_concurrent_positions_reached")
                    continue
                budget_per_trade = max(
                    min(current_capital * base_budget_pct, total_value * max_position_pct),
                    5000.0,
                )
                min_lot_cost = float(price) * 100.0
                max_affordable_budget = max(
                    0.0,
                    min(float(current_capital), float(total_value) * max_position_pct),
                )
                if budget_per_trade < min_lot_cost <= max_affordable_budget:
                    budget_per_trade = min_lot_cost
                shares = int(budget_per_trade / price / 100) * 100
                if shares < 100 and min_lot_cost > max_affordable_budget:
                    scaled = await _maybe_scale_empty_account_for_min_lot(
                        code=code,
                        price=price,
                        min_lot_cost=min_lot_cost,
                        max_affordable_budget=max_affordable_budget,
                    )
                    if scaled:
                        budget_per_trade = max(
                            min(current_capital * base_budget_pct, total_value * max_position_pct),
                            5000.0,
                        )
                        max_affordable_budget = max(
                            0.0,
                            min(float(current_capital), float(total_value) * max_position_pct),
                        )
                        if budget_per_trade < min_lot_cost <= max_affordable_budget:
                            budget_per_trade = min_lot_cost
                        shares = int(budget_per_trade / price / 100) * 100
                if shares < 100:
                    reason = "min_lot_unaffordable" if min_lot_cost > max_affordable_budget else "shares_lt_100"
                    _skip(reason)
                    continue
            else:
                position = dict(positions.get(code) or {})
                shares = int(position.get('quantity') or 0)
                # P0 FIX: fallback to open_trade_positions if no account-level position
                if shares <= 0:
                    trade_position = dict(open_trade_positions.get(code) or {})
                    shares = int(trade_position.get('quantity') or 0)
                if shares <= 0:
                    _skip("sell_without_position")
                    continue
            signal_id = _build_signal_id(strategy['id'], dict(signal or {}), signal_date, code, direction)
            bound_position = open_trade_positions.get(code) if direction == 'sell' else None
            position_id = str((bound_position or {}).get('position_id') or '').strip()
            if not position_id:
                position_id = _build_position_id(strategy['id'], account_id, code, signal_id)
            saved_order = await _persist_order(
                code=code,
                direction=direction,
                shares=shares,
                price=_order_price(price, direction),
                source='observe_paper_diagnostic' if entry_is_observe_paper else 'strategy_signal',
                signal_id=signal_id,
                position_id=position_id,
            )
            if saved_order is None:
                _skip("order_persist_failed")
                continue
            created.append(saved_order)
            await _maybe_seed_position(
                code=code,
                direction=direction,
                signal_id=signal_id,
                position_id=position_id,
                saved_order=saved_order,
            )
            await _persist_signal_evidence(
                db,
                strategy,
                signal_id=signal_id,
                position_id=position_id,
                account_id=account_id,
                signal_date=signal_date,
                code=code,
            )
            existing_keys.add((code, direction))
            if direction == 'buy':
                active_position_codes.add(code)
                current_open_slots += 1

        if created or skipped:
            await self._record_domain_event(
                db,
                strategy['id'],
                'incubation.orders_synced',
                {
                    'account_id': account_id,
                    'signal_date': str(signal_date),
                    'created_count': len(created),
                    'skipped_count': skipped,
                    'skip_reason_counts': dict(skip_reason_counts),
                    'blocked_by_execution_guard': blocked_by_execution_guard,
                    'execution_guard': execution_guard,
                    'capital_scaled_for_min_lot': capital_scaled_for_min_lot,
                    'capital_scale_events': list(capital_scale_events),
                    'codes': [item.get('code') for item in created if item.get('code')],
                },
                correlation_id=str(signal_date),
            )

        return {
            'strategy_id': strategy['id'],
            'account_id': account_id,
            'created_count': len(created),
            'skipped_count': skipped,
            'skip_reason_counts': dict(skip_reason_counts),
            'blocked_by_execution_guard': blocked_by_execution_guard,
            'execution_guard': execution_guard,
            'capital_scaled_for_min_lot': capital_scaled_for_min_lot,
            'capital_scale_events': list(capital_scale_events),
            'orders': created,
        }

    async def force_close_open_positions(
        self,
        db,
        strategy: dict,
        signal_date: date,
        *,
        reason: str = 'replay_window_end_forced_exit',
        source: str = 'history_replay',
        codes=None,
        position_ids=None,
    ) -> dict:
        ensure = await self.ensure_account(db, strategy)
        account = ensure['account']
        account_id = account['id']
        runtime_playbook = _runtime_playbook_for_strategy(strategy)
        entry_policy = dict(runtime_playbook.get("entry_policy") or {})
        order_style = str(entry_policy.get("order_style") or "marketable_limit").strip().lower() or "marketable_limit"
        max_slippage_bps = max(0.0, _safe_float(entry_policy.get("max_slippage_bps"), 0.0))
        list_orders_method = _get_async_db_method(db, 'list_strategy_paper_orders')
        if list_orders_method is not None:
            existing_orders = await list_orders_method(strategy['id'], signal_date)
        else:
            async with db.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM paper_orders WHERE strategy_id=$1 AND signal_date=$2",
                    strategy['id'], signal_date,
                )
            existing_orders = [dict(row) for row in rows]
        # An exit-signal decision names concrete positions. A cancelled
        # order, or a sale in another account, cannot fulfill that decision.
        selected_positions = None if position_ids is None else {str(item) for item in position_ids}
        existing_keys = {
            (row.get('code'), row.get('direction'))
            for row in existing_orders
            if selected_positions is None or (
                row.get('account_id') in (None, account_id)
                and row.get('status') not in {'cancelled', 'canceled', 'rejected', 'expired', 'failed'}
                and (row.get('status') != 'filled' or not row.get('position_id')
                     or str(row['position_id']) in selected_positions)
            )
        }
        existing_keys |= await self._carried_pending_keys(
            db, strategy_id=strategy['id'], account_id=account_id, signal_date=signal_date,
        )
        positions = {
            str(item.get('stock_code') or '').strip(): dict(item)
            for item in await self._list_positions(db, account_id)
            if int(item.get('quantity') or 0) > 0
        }
        allowed_codes = {
            str(code or '').strip()
            for code in list(codes or [])
            if str(code or '').strip()
        }
        reconciled_before_close = False
        if allowed_codes and not allowed_codes.issubset(set(positions.keys())):
            try:
                from .execution import paper
                reconcile = await paper.reconcile_account_state(
                    db,
                    account_id,
                    refresh_prices=False,
                    force=True,
                )
                reconciled_before_close = bool((reconcile or {}).get('reconciled'))
                positions = {
                    str(item.get('stock_code') or '').strip(): dict(item)
                    for item in await self._list_positions(db, account_id)
                    if int(item.get('quantity') or 0) > 0
                }
            except Exception as exc:
                logger.debug(
                    "StrategyIncubationService: reconcile before force close failed for %s/%s: %s",
                    strategy.get('id'),
                    account_id,
                    exc,
                )
        if allowed_codes:
            positions = {
                code: position
                for code, position in positions.items()
                if code in allowed_codes
            }
        list_trade_positions = _get_async_db_method(db, "list_strategy_trade_positions")
        trade_positions = (
            await list_trade_positions(strategy_id=strategy['id'], account_id=account_id, limit=200)
            if list_trade_positions is not None
            else []
        )
        open_trade_positions: dict[str, dict] = {}
        for row in list(trade_positions or []):
            item = dict(row or {})
            code = str(item.get("code") or "").strip()
            status = str(item.get("status") or "").strip().lower()
            if selected_positions is not None and (
                status != "open" or str(item.get("position_id")) not in selected_positions
            ):
                continue
            if code and status in {"pending_entry", "open"}:
                open_trade_positions[code] = item

        def _order_price(base_price: float) -> float:
            if order_style != "marketable_limit" or max_slippage_bps <= 0:
                return round(float(base_price), 4)
            multiplier = max(0.0, 1.0 - (max_slippage_bps / 10000.0))
            return round(float(base_price) * multiplier, 4)

        created = []
        skipped = 0
        save_order_method = _get_async_db_method(db, 'save_paper_order')

        for code, position in list(positions.items()):
            if selected_positions is not None and code not in open_trade_positions:
                # The holding may have changed since the candidate query.
                skipped += 1
                continue
            if (code, 'sell') in existing_keys:
                skipped += 1
                continue
            shares = int(position.get('quantity') or 0)
            if shares <= 0:
                skipped += 1
                continue
            latest_price = await self._price_on_or_before(db, code, signal_date)
            if latest_price is None or latest_price <= 0:
                skipped += 1
                continue
            open_position = dict(open_trade_positions.get(code) or {})
            signal_id = _build_signal_id(
                strategy['id'],
                {'reason': reason, 'forced_exit': True},
                signal_date,
                code,
                'sell',
            )
            position_id = str(
                (open_position or {}).get('position_id')
                or _build_position_id(strategy['id'], account_id, code, signal_id)
            )
            order = {
                'account_id': account_id,
                'strategy_id': strategy['id'],
                'signal_date': signal_date,
                'source': source,
                'code': code,
                'direction': 'sell',
                'shares': shares,
                'price': _order_price(latest_price),
                'order_type': 'marketable_limit',
                'status': 'pending',
                'signal_id': signal_id,
                'position_id': position_id,
                'reason': reason,
            }
            if save_order_method is not None:
                saved_order = await save_order_method(order)
            else:
                async with db.acquire() as conn:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO paper_orders
                            (account_id, strategy_id, signal_date, source, code, direction, shares, price,
                             order_type, status, signal_id, position_id, reason, created_at, updated_at)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8,
                                $9, $10, $11, $12, $13, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                        RETURNING *
                        """,
                        account_id,
                        strategy['id'],
                        signal_date,
                        source,
                        code,
                        'sell',
                        shares,
                        _order_price(latest_price),
                        'marketable_limit',
                        'pending',
                        signal_id,
                        position_id,
                        reason,
                    )
                saved_order = dict(row) if row else None
            if not saved_order:
                skipped += 1
                continue
            created.append(saved_order)
            await _persist_runtime_signal_evidence(
                db,
                strategy,
                signal_id=signal_id,
                position_id=position_id,
                account_id=account_id,
                signal_date=signal_date,
                code=code,
                reason=reason,
            )
            await _save_trade_position_seed(
                db,
                {
                    'position_id': position_id,
                    'strategy_id': strategy['id'],
                    'account_id': account_id,
                    'signal_id': signal_id,
                    'code': code,
                    'direction': 'long',
                    'status': 'pending_exit',
                    'entry_order_id': (open_position or {}).get('entry_order_id'),
                    'exit_order_id': str(saved_order.get('id')) if saved_order else None,
                    'opened_at': (open_position or {}).get('opened_at') or self._execution_timestamp(signal_date),
                    'last_trade_time': (open_position or {}).get('last_trade_time') or self._execution_timestamp(signal_date),
                },
            )
            existing_keys.add((code, 'sell'))

        if created or skipped:
            await self._record_domain_event(
                db,
                strategy['id'],
                'incubation.replay_window_force_close',
                {
                    'account_id': account_id,
                    'signal_date': str(signal_date),
                    'created_count': len(created),
                    'skipped_count': skipped,
                    'reason': reason,
                    'requested_codes': sorted(allowed_codes),
                    'reconciled_before_close': reconciled_before_close,
                    'codes': [item.get('code') for item in created if item.get('code')],
                },
                correlation_id=f"{signal_date}:force_close",
                severity='warning' if created else 'info',
            )

        return {
            'strategy_id': strategy['id'],
            'account_id': account_id,
            'created_count': len(created),
            'skipped_count': skipped,
            'requested_codes': sorted(allowed_codes),
            'reconciled_before_close': reconciled_before_close,
            'orders': created,
            'reason': reason,
        }

    # Fix #12: 6 阶段孵化映射
    @staticmethod
    def _derive_incubation_stage(overview: dict, open_risk_count: int = 0) -> str:
        """根据信号质量与风险状态推导当前阶段。"""
        return _metrics.derive_incubation_stage(overview, open_risk_count)

    async def record_metrics(self, db, strategy: dict, metric_date: Optional[date] = None) -> Optional[dict]:
        return await _metrics.record_metrics(
            self,
            db,
            strategy,
            metric_date,
            get_async_db_method=_get_async_db_method,
            default_capital=DEFAULT_INCUBATION_CAPITAL,
            as_day=_as_day,
        )

    async def process_strategies(self, db, strategies: list[dict], signal_date: Optional[date] = None) -> dict:
        session_source = 'caller'
        if signal_date is None:
            # Was date.today(): a weekend run dated orders, fills and NAV with
            # a session absent from kline_1d.
            from aiask_quant_core.market_session import resolve_session_date

            session = await resolve_session_date(db)
            signal_date, session_source = session['date'], session['source']
        accounts_bound = 0
        orders_created = 0
        orders_filled = 0
        rejected_orders = 0
        nav_snapshots = 0
        metrics_recorded = 0
        skip_reason_counts: dict[str, int] = {}
        items = []
        for strategy in strategies:
            try:
                # Normalize JSON-text params/factor_weights from SQLite rows.
                if not isinstance(strategy, dict):
                    continue
                strategy = dict(strategy)
                for key in ("params", "factor_weights"):
                    value = strategy.get(key)
                    if isinstance(value, str):
                        text = value.strip()
                        if not text:
                            strategy[key] = {}
                        else:
                            try:
                                import json as _json
                                strategy[key] = _json.loads(text)
                            except Exception:
                                strategy[key] = {}
                    elif value is None:
                        strategy[key] = {}
                ensure = await self.ensure_account(db, strategy)
                accounts_bound += 1 if ensure.get('created') else 0
                sync_result = await self.sync_signals_to_orders(db, strategy, signal_date)
                settle_result = await self.settle_orders(db, strategy, signal_date)
                metric = await self.record_metrics(db, strategy, signal_date)
                orders_created += int(sync_result.get('created_count') or 0)
                orders_filled += int(settle_result.get('filled_count') or 0)
                rejected_orders += int(settle_result.get('rejected_count') or 0)
                nav_snapshots += 1 if settle_result.get('nav_snapshot') else 0
                metrics_recorded += 1 if metric else 0
                for reason, count in dict(sync_result.get('skip_reason_counts') or {}).items():
                    token = str(reason or 'unknown').strip() or 'unknown'
                    skip_reason_counts[token] = int(skip_reason_counts.get(token) or 0) + int(count or 0)
                items.append({
                    'strategy_id': strategy.get('id'),
                    'account_id': (ensure.get('account') or {}).get('id'),
                    'orders_created': sync_result.get('created_count', 0),
                    'orders_skipped': sync_result.get('skipped_count', 0),
                    'skip_reason_counts': dict(sync_result.get('skip_reason_counts') or {}),
                    'orders_filled': settle_result.get('filled_count', 0),
                    'rejected_orders': settle_result.get('rejected_count', 0),
                    'expired_orders': settle_result.get('expired_count', 0),
                    'deferred_counts': dict(settle_result.get('deferred_counts') or {}),
                    'nav': (settle_result.get('nav_snapshot') or {}).get('total_value'),
                    'decision': (metric or {}).get('decision'),
                })
            except Exception as exc:
                logger.warning('StrategyIncubationService.process_strategies failed for %s: %s', strategy.get('id'), exc)
                items.append({'strategy_id': strategy.get('id'), 'error': str(exc)})
        return {
            'count': len(strategies),
            'signal_date': str(signal_date),
            'session_source': session_source,
            'accounts_bound': accounts_bound,
            'orders_created': orders_created,
            'orders_filled': orders_filled,
            'rejected_orders': rejected_orders,
            'skip_reason_counts': dict(skip_reason_counts),
            'nav_snapshots': nav_snapshots,
            'metrics_recorded': metrics_recorded,
            'items': items,
        }

    async def _resolve_replay_dates(
        self,
        db,
        strategy: dict,
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_market_days: bool = True,
        max_dates: int = 1500,
    ) -> list[date]:
        return await _replay.resolve_replay_dates(
            db,
            strategy,
            start_date=start_date,
            end_date=end_date,
            include_market_days=include_market_days,
            max_dates=max_dates,
            logger=logger,
            resolve_strategy_target_codes=_resolve_strategy_target_codes,
            date_type=date,
        )

    async def replay_strategy_history(
        self,
        db,
        strategy: dict,
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_market_days: bool = True,
        max_dates: int = 1500,
        force_close_open_positions: bool = False,
        run_acceptance: bool = True,
    ) -> dict:
        return await _replay.replay_strategy_history(
            self,
            db,
            strategy,
            start_date=start_date,
            end_date=end_date,
            include_market_days=include_market_days,
            max_dates=max_dates,
            force_close_open_positions=force_close_open_positions,
            run_acceptance=run_acceptance,
        )

    async def replay_strategies_history(
        self,
        db,
        strategies: list[dict],
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_market_days: bool = True,
        max_dates: int = 1500,
        force_close_open_positions: bool = False,
        run_acceptance: bool = True,
    ) -> dict:
        return await _replay.replay_strategies_history(
            self,
            db,
            strategies,
            start_date=start_date,
            end_date=end_date,
            include_market_days=include_market_days,
            max_dates=max_dates,
            force_close_open_positions=force_close_open_positions,
            run_acceptance=run_acceptance,
            logger=logger,
        )


_incubation_service: Optional[StrategyIncubationService] = None


def get_strategy_incubation_service() -> StrategyIncubationService:
    global _incubation_service
    if _incubation_service is None:
        _incubation_service = StrategyIncubationService()
    return _incubation_service

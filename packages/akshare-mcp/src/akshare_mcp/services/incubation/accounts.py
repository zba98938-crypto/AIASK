"""Incubation account binding and idempotent stage transitions."""
from __future__ import annotations

import json
from typing import Optional
from uuid import uuid4

from aiask_quant_core.incubation_stages import normalize_incubation_stage
from .support import (
    DEFAULT_INCUBATION_CAPITAL, DEFAULT_INCUBATION_RULES, _get_async_db_method, _get_db_acquire,
    _safe_float, _safe_rules_dict,
)


class PaperAccountStore:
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

    async def _bind_account(self, db, strategy: dict, stage: str = 'warmup', source_run_id: Optional[str] = None, *, risk_rules) -> dict:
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
                'risk_rules': risk_rules(strategy),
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

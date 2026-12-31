"""The sample denominator is fixed before health checks and stratification."""
import hashlib
import json
import sqlite3
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from akshare_mcp.services.factor_mining_factory.engines import context as ctx
from akshare_mcp.services.factor_mining_factory.engines.context import MiningContext


def market(conn):
    conn.executescript('''
        CREATE TABLE stocks(stock_code TEXT PRIMARY KEY, industry TEXT, market TEXT, market_cap REAL, list_status TEXT);
        CREATE TABLE kline_1d(time TEXT, code TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER, amount REAL, updated_at TEXT);
    ''')
    for i in range(1, 9):
        code = f'{i:06d}'
        conn.execute('INSERT INTO stocks VALUES (?,?,?,?,?)', (code, 'bank', 'SZ', i, 'D' if i == 4 else 'L'))
        if i == 2:
            continue
        for offset in range(499 if i == 3 else 500):
            day = date(2022, 1, 1) + timedelta(days=(offset if i != 6 else 499) - (15 if i == 5 else 0))
            amount = None if i == 7 else 100
            conn.execute('INSERT INTO kline_1d VALUES (?, ?, 1, 2, 1, 1.5, 10, ?, ?)',
                         (day.isoformat(), code, amount, '2026-12-29T16:00:00+08:00'))
    conn.execute("INSERT INTO kline_1d VALUES ('2030-10-01','sh000001',1,2,1,1.5,10,10,NULL)")
    conn.commit()
    return SimpleNamespace(conn=conn)


@pytest.mark.asyncio
async def test_requested_sample_preserves_every_exclusion_and_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(ctx, 'TARGET_VALIDATION_UNIVERSE_SIZE', 1)
    with sqlite3.connect(tmp_path / 'market.db') as conn:
        db = market(conn)
        requested = [f'{i:06d}' for i in range(1, 10)] + ['000001', 'sh000001']
        context = await MiningContext.build(db=db, codes=requested)
        assert context.validation_codes == ['000008']
        health = context.validation_universe_health
        assert health['point_in_time'] is False
        assert health['scope'] == 'conditional_sample'
        assert health['sample_denominator'] == 10
        assert health['eligible_count'] == 2
        assert health['rejected_codes'] == {
            '000002': 'missing_kline_history', '000003': 'bars_below_min', '000004': 'delisted',
            '000005': 'latest_date_stale', '000006': 'duplicate_trade_dates',
            '000007': 'field_missing_ratio_high', '000009': 'missing_kline_history',
            'sh000001': 'outside_stock_scope',
        }
        snap = health['selection_snapshot']
        assert snap['not_sampled'] == ['000001']
        assert snap['selected'] == ['000008']
        assert snap['members']['000006']['bars'] == 1
        assert snap['members']['000006']['rows'] == 500
        assert snap['members']['000008']['last_update'] == '2026-12-29T16:00:00+08:00'
        assert snap['members']['000008']['availability'] == 'unknown'
        assert set(snap['members']) == set(requested)
        assert set(health['rejected_codes']) | set(snap['not_sampled']) | set(snap['selected']) == set(requested)
        assert health['selection_sha256'] == hashlib.sha256(json.dumps(
            snap, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()
        again = await MiningContext.build(db=db, codes=requested[::-1])
        assert again.validation_universe_health['selection_sha256'] == health['selection_sha256']
        conn.execute("UPDATE stocks SET industry='energy' WHERE stock_code='000008'")
        changed = await MiningContext.build(db=db, codes=requested)
        assert changed.validation_universe_health['selection_sha256'] != health['selection_sha256']


@pytest.mark.asyncio
async def test_all_stocks_keeps_history_only_and_catalog_only_rows(tmp_path):
    with sqlite3.connect(tmp_path / 'all.db') as conn:
        db = market(conn)
        conn.execute("DELETE FROM stocks WHERE stock_code='000005'")
        health = (await MiningContext.build(db=db)).validation_universe_health
        assert health['sample_denominator'] == 8
        assert health['rejected_codes']['000002'] == 'missing_kline_history'
        assert health['rejected_codes']['000005'] == 'latest_date_stale'
        assert health['selection_snapshot']['members']['000005']['catalog_present'] is False
        assert 'sh000001' not in health['selection_snapshot']['members']


@pytest.mark.asyncio
async def test_health_query_unavailable_does_not_discard_requested_names():
    health = (await MiningContext.build(db=object(), codes=['600000', '600001'])).validation_universe_health
    assert health['sample_denominator'] == 2
    assert health['rejected_codes'] == {'600000': 'health_query_unavailable', '600001': 'health_query_unavailable'}
    assert health['selection_snapshot']['source_status'] == 'source_failed'
    no_scope = (await MiningContext.build(db=object())).validation_universe_health
    assert no_scope['sample_denominator'] is None


@pytest.mark.asyncio
async def test_empty_tables_distinct_from_unreachable_and_blank_requests(tmp_path):
    with sqlite3.connect(tmp_path / 'empty.db') as conn:
        db = market(conn)
        blank = await MiningContext.build(db=db, codes=['  '])
        assert not blank.validation_codes
        assert blank.validation_universe_health['sample_denominator'] == 0
        conn.execute('DELETE FROM kline_1d')
        health = (await MiningContext.build(db=db)).validation_universe_health
        assert health['sample_denominator'] == 8
        assert health['selection_snapshot']['source_status'] == 'measured'
        assert health['rejected_codes']['000001'] == 'missing_kline_history'
        assert health['rejected_codes']['000004'] == 'delisted'

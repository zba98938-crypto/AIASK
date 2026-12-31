"""Check raw observations before they can support a tradeability certificate."""
from datetime import date
from math import isfinite
from zoneinfo import ZoneInfo
from ..contracts.evidence import instant


def day(value):
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        return instant(value).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
    except (ValueError, OverflowError):
        return None


def fold_days(raw):
    return [day(d) for fold in raw.get('oos_folds') or [] if isinstance(fold, dict)
            for d in fold.get('trading_dates') or []]


def check_windows(raw):
    errors = []
    dates = fold_days(raw)
    if not all(dates) or dates != sorted(set(dates)):
        errors.append('oos_dates_invalid_or_unordered')
    for fold in raw.get('oos_folds') or []:
        if not isinstance(fold, dict) or len(fold.get('daily_net_returns') or []) != len(fold.get('trading_dates') or []):
            errors.append('oos_dates_return_count_mismatch')
    holdout = raw.get('final_holdout') or {}
    start, end = day(holdout.get('start')), day(holdout.get('end'))
    if not start or not end or start > end or any(d and d >= start for d in dates):
        errors.append('final_holdout_dates_invalid_or_overlapping')
    if holdout.get('access_count') != 0 or holdout.get('opened_for_candidate_selection') is not False:
        errors.append('holdout_access_not_proven_blind')
    return errors


def check_matrix(raw, matrix, returns):
    data = raw['multiple_testing']
    errors = []
    days = fold_days(raw)
    if not all(days) or days != [day(d) for d in data.get('trading_dates') or []] or len(days) != len(returns):
        errors.append('trial_dates_mismatch')
    ids = data.get('trial_ids') or []
    if (len(ids) != matrix.shape[1] or not all(isinstance(i, str) and i.strip() for i in ids)
            or len(set(ids)) != len(ids) or data.get('selected_trial_id') not in ids
            or not data.get('trial_family_id') or data.get('registered_trial_ids') != ids):
        errors.append('trial_family_incomplete')
    elif matrix[:, ids.index(data['selected_trial_id'])].tolist() != list(returns):
        errors.append('trial_selected_column_mismatch')
    benchmark = data.get('benchmark_returns') or []
    if (not data.get('benchmark_id') or len(benchmark) != len(returns)
            or not all(type(x) in (float, int) and isfinite(x) for x in benchmark)):
        errors.append('trial_benchmark_invalid')
    if not data.get('cost_model_version') or data.get('cost_model_version') != raw.get('cost_model_version'):
        errors.append('trial_cost_model_mismatch')
    if data.get('frequency') != 'daily' or data.get('return_definition') != 'net':
        errors.append('trial_return_basis_invalid')
    return errors


def check_binding(item, bt, paper, profile):
    errors = []
    symbols = (profile.get('universe') or {}).get('symbols') or []
    for leg, evidence in [('backtest', bt), ('paper', paper)]:
        if not evidence:
            continue
        for field in ['execution_version', 'code_version'] + (['account_id'] if leg == 'paper' else []):
            if not item.get(field) or not evidence.get(field):
                errors.append(f'{leg}_{field}_missing')
            elif item[field] != evidence.get(field):
                errors.append(f'{leg}_{field}_unbound')
    for event in (bt.get('execution') or {}).get('order_fill_events') or []:
        if not isinstance(event, dict) or event.get('symbol') not in symbols:
            errors.append('execution_symbol_unbound')
    for name in ('nav_observations','closed_round_trips'):
        for row in paper.get(name) or []:
            if not isinstance(row, dict):
                errors.append('paper_row_invalid')
                continue
            if any(not row.get(k) or row[k] != paper.get(k) for k in ('account_id','execution_version')):
                errors.append('paper_row_unbound')
            if name == 'nav_observations':
                observed = day(paper.get('observed_at'))
                if observed and (day(row.get('date')) or 'invalid') > observed:
                    errors.append('paper_nav_outside_window')
            else:
                if row.get('symbol') not in symbols:
                    errors.append('paper_symbol_unbound')
                if row.get('signal_source_kind') != 'native':
                    errors.append('paper_signal_not_native')
    return errors

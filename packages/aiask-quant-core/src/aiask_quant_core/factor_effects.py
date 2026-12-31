"""Recomputable factor diagnostics. Never grants pool admission."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import math

import numpy as np


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def correlation(x, y):
    x, y = np.asarray(x), np.asarray(y)
    if min(np.ptp(x), np.ptp(y)) < 1e-12:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def exposure(rows, scores, returns):
    if any(not r.get('industry') or not number(r.get('market_cap')) or r['market_cap'] <= 0 for r in rows):
        return {'status': 'missing_exposures'}
    size = np.log([r['market_cap'] for r in rows])
    industry = np.array([r['industry'] for r in rows])
    groups = sorted(set(industry))
    design = np.column_stack([size] + [industry == g for g in groups])
    data = np.column_stack([scores, returns])
    beta, _, rank, _ = np.linalg.lstsq(design, data, rcond=None)
    residuals = data - design @ beta
    return {'status': 'measured', 'log_size_correlation': correlation(scores, size),
            'industry_mean_score': {g: float(np.mean(scores[industry == g])) for g in groups},
            'neutral_ic': correlation(*residuals.T) if len(rows) - rank >= 2 else None}


def build_effects(contract, observations):
    """Use predeclared membership and aligned, non-overlapping forward periods.

    Group returns model separate cash-to-cash portfolios. Blocked entries stay
    in cash. An unverified exit makes the economic result unmeasurable.
    """
    for key in ('candidate_version', 'formula_hash', 'snapshot_id', 'adjustment', 'benchmark_id',
                'cost_version', 'registered_on', 'dates'):
        if not contract.get(key):
            raise ValueError('missing_' + key)
    direction = contract.get('direction')
    if type(direction) is not int or direction not in (-1, 1):
        raise ValueError('invalid_direction')
    minimum = contract['min_cross_section']
    coverage = contract['min_coverage']
    if type(minimum) is not int or minimum < 3 or not number(coverage) or not 0 < coverage <= 1:
        raise ValueError('invalid_coverage_contract')
    previous = date.fromisoformat(contract['registered_on'])
    daily = []
    increments = []
    for day, spec in sorted(contract['dates'].items()):
        start, end = date.fromisoformat(day), date.fromisoformat(spec['end'])
        if start <= previous or end <= start:
            raise ValueError('overlap_or_late_registration')
        previous = end
        members = spec['members']
        if not members or len(set(members)) != len(members):
            raise ValueError('invalid_universe')
        records = observations.get(day, [])
        lookup = {r['code']: r for r in records}
        if len(lookup) != len(records):
            raise ValueError('duplicate_observation')
        rows, excluded = [], {}
        for code in sorted(members):
            row = lookup.get(code, {})
            if not number(row.get('factor_value')) or not number(row.get('future_return')):
                excluded[code] = 'missing_observation'
            elif row.get('end') != spec['end']:
                excluded[code] = 'unaligned_label'
            else:
                rows.append(dict(row, **{'attributes': members[code]}))
        record = dict(date=day, end=spec['end'], universe=len(members), effective_n=len(rows),
                      coverage=len(rows)/len(members), excluded=excluded, status='insufficient_sample')
        daily.append(record)
        if len(rows) < minimum or record['coverage'] < coverage:
            continue
        raw = np.array([r['factor_value'] for r in rows], dtype=float)
        returns = np.array([r['future_return'] for r in rows], dtype=float)
        scores = direction * raw
        record.update(raw_ic=correlation(raw, returns), signed_ic=correlation(scores, returns),
                      exposure=exposure([r['attributes'] for r in rows], scores, returns))
        if record['raw_ic'] is None or excluded:
            record['status'] = 'unmeasurable_ic' if record['raw_ic'] is None else 'incomplete_portfolio'
            continue
        groups = []
        for indices in np.array_split(np.argsort(scores, kind='stable'), 3):
            bucket = [rows[i] for i in indices]
            group = dict(codes=[r['code'] for r in bucket], unconstrained_return=float(np.mean(returns[indices])),
                         blocked=[], status='missing_execution')
            groups.append(group)
            gross = costs = turnover = 0.0
            for r in bucket:
                attr = r['attributes']
                if attr.get('entry_allowed') is False:
                    group['blocked'].append(r['code'])
                    continue
                capacity, cost = attr.get('capacity_fraction'), attr.get('round_trip_cost')
                if (attr.get('entry_allowed') is not True or attr.get('exit_allowed') is not True
                        or not number(capacity) or not 0 <= capacity <= 1 or not number(cost) or cost < 0):
                    break
                weight = capacity / len(bucket)
                turnover += weight
                gross += weight * r['future_return']
                costs += weight * cost
            else:
                group.update(status='measured', one_way_turnover=turnover, gross_return=gross,
                             cost=costs, net_return=gross-costs)
        record.update(groups=groups, status='incomplete_evidence')
        if all(g['status'] == 'measured' for g in groups) and number(spec.get('benchmark_return')):
            delta = groups[-1]['net_return'] - spec['benchmark_return']
            record.update(net_increment=delta, benchmark_return=spec['benchmark_return'])
            if record['exposure'].get('neutral_ic') is not None:
                record['status'] = 'measured'
                increments.append(delta)
    complete = len(increments) == len(daily)
    summary = {'status': 'incomplete', 'period_count': len(daily), 'measured_count': len(increments)}
    if complete and len(increments) >= 2:
        mean = float(np.mean(increments))
        se = float(np.std(increments, ddof=1) / math.sqrt(len(increments)))
        summary.update(status='measured', mean_increment=mean, standard_error=se,
                       uncertainty_method='nonoverlapping_periods_iid_standard_error')
    result = dict(version='factor_effects.v1', contract=contract, observations=observations,
                  daily=daily, summary=summary, portfolio='equal_weight_terciles_cash_to_cash',
                  admission_granted=False)
    return dict(result, sha256=digest(result))


def verify_effects(package):
    return package == build_effects(package['contract'], package['observations'])

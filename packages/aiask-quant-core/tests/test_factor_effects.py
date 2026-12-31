import json
import pytest
from aiask_quant_core.factor_effects import build_effects, verify_effects


def fixture():
    contract = dict(candidate_version='v1', formula_hash='formula', snapshot_id='snap', adjustment='point_in_time',
                    benchmark_id='index', cost_version='fees1', registered_on='2025-12-30', dates={},
                    direction=-1, min_cross_section=5, min_coverage=.9)
    data = {}
    for month in ('01', '02'):
        day, end = f'2026-{month}-05', f'2026-{month}-12'
        members = {str(i): dict(industry=str(i%2), market_cap=100+i*i, entry_allowed=i != 1,
                                exit_allowed=True, capacity_fraction=.5, round_trip_cost=.01) for i in range(9)}
        contract['dates'][day] = dict(members=members, end=end, benchmark_return=.01)
        data[day] = [dict(code=str(i), end=end, factor_value=i, future_return=.1-i*.01) for i in range(9)]
    return contract, data


def test_recompute_and_costs():
    c, data = fixture()
    package = build_effects(c, data)
    assert verify_effects(json.loads(json.dumps(package)))
    row = package['daily'][0]
    assert row['signed_ic'] == pytest.approx(1)
    assert row['raw_ic'] == pytest.approx(-1)
    assert row['exposure']['neutral_ic'] == pytest.approx(1)
    assert row['exposure']['log_size_correlation'] < -.9
    assert row['groups'][-1]['blocked'] == ['1']
    assert row['groups'][-1]['one_way_turnover'] == pytest.approx(1/3)
    assert package['summary']['mean_increment'] == pytest.approx((.1+.08-.02)/6-.01)
    c['dates']['2026-01-05']['members']['0']['round_trip_cost'] = .05
    assert not verify_effects(package)
    assert build_effects(c, data)['summary']['mean_increment'] < package['summary']['mean_increment']


@pytest.mark.parametrize('case', ['missing','exit','label','small','exposure'])
def test_incomplete_not_dropped(case):
    c, data = fixture()
    day = '2026-01-05'
    attr = c['dates'][day]['members']['0']
    if case == 'missing':
        data[day].pop()
    elif case == 'exit':
        attr['exit_allowed'] = False
    elif case == 'label':
        data[day][0]['end'] = '2026-01-13'
    elif case == 'small':
        data[day] = data[day][:3]
    else:
        del attr['industry']
    package = build_effects(c, data)
    assert package['summary'] == dict(status='incomplete', period_count=2, measured_count=1)
    assert not package['admission_granted']


def test_reversal_and_overlapping_labels():
    c, data = fixture()
    for row in data['2026-02-05']:
        row['future_return'] *= -1
    assert build_effects(c, data)['daily'][1]['signed_ic'] == pytest.approx(-1)
    c['dates']['2026-01-05']['end'] = '2026-02-06'
    with pytest.raises(ValueError, match='overlap'):
        build_effects(c, data)

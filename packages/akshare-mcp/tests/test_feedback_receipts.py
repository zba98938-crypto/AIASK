from copy import deepcopy
import pytest
from strategy_factory.application.submission.feedback import FactorFeedback
from akshare_mcp.services.factor_mining_factory.feedback.performance_writer import FactorPerformanceFeedbackWriter


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['ok','refused','lost','wrong','error','missing','invalid'])
async def test_factor_receipt(mode):
    class Store:
        row = None

        async def save_strategy_domain_event(self, event):
            self.row = deepcopy(event)
            return {'written': False} if mode == 'refused' else event

        async def list_strategy_domain_events(self, **kwargs):
            if mode == 'error':
                raise TimeoutError()
            if mode == 'wrong':
                self.row['payload']['realized_ic'] = 1
            return [] if mode == 'lost' else [self.row]

        async def report_factor_performance(self, factor_id, strategy_id, metrics):
            return await FactorPerformanceFeedbackWriter().write_factor_performance(
                self, factor_id=factor_id, strategy_id=strategy_id, **metrics)

    db = Store()
    result = await FactorFeedback(providers=None, gateway=db).report(
        candidate={'factor_pool_factor_id':'f'}, strategy_id='s', gate={'passed':True}, read_only=False,
        validation_report=None, metrics={'ic_mean': {'missing':None,'invalid':float('nan')}.get(mode,0),
                                         'turnover_rate':0,'turnover':1})
    assert result['reported'] is (mode == 'ok')
    if mode in ('invalid','missing'):
        assert db.row is None
    else:
        assert db.row['payload']['realized_turnover'] == 0
        assert db.row['payload']['realized_cost'] is None

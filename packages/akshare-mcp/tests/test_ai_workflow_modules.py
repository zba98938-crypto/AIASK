"""Exercise the workflow registration boundary without a live host or data provider."""
import asyncio
import inspect

import pytest

from akshare_mcp.tools import ai_workflows


class Registry:
    def __init__(self):
        self.tools = {}

    def tool(self, **metadata):
        def bind(fn):
            assert fn.__name__ not in self.tools
            self.tools[fn.__name__] = fn, metadata
            return fn
        return bind


@pytest.fixture
def workflows():
    registry = Registry()
    ai_workflows.register(registry)
    return registry.tools


def test_workflows_bind_in_order_with_independent_registries(workflows):
    other = Registry()
    ai_workflows.register(other)
    assert list(workflows) == list(other.tools) == [
        'analyze_stock_workflow', 'analyze_stock_product_workflow', 'factor_candidate_workflow',
        'strategy_review_workflow', 'prediction_diagnosis_workflow', 'data_quality_workflow',
        'ai_workflow_artifact',
    ]
    for name, (fn, metadata) in workflows.items():
        assert inspect.iscoroutinefunction(fn)
        assert inspect.signature(fn) == inspect.signature(other.tools[name][0])
        assert metadata == other.tools[name][1]
        if name == 'ai_workflow_artifact':
            assert not metadata
        else:
            assert metadata['title'] and metadata['description'] and metadata['structured_output']


def test_stock_workflows_stop_at_invalid_code(workflows, monkeypatch):
    async def reject(*, code):
        return None, None, 'not a listed security'

    for name in ('analyze_stock_workflow', 'analyze_stock_product_workflow'):
        fn, _ = workflows[name]
        monkeypatch.setattr(inspect.getmodule(fn), 'resolve_existing_security_code_async', reject)
        result = asyncio.run(fn(code='unknown'))
        assert not result['success'] and result['error'] == 'not a listed security'
        assert result['meta']['quality']['status'] == 'invalid_params'


def test_factor_workflow_deduplicates_and_bounds_generation(workflows, monkeypatch):
    calls = []

    async def manager(*, action, params):
        calls.append((action, params))
        return {'success': True, 'data': {'artifact_id': 'unit-id', 'expression': 'rank(close)'}}

    fn, _ = workflows['factor_candidate_workflow']
    monkeypatch.setattr(inspect.getmodule(fn), 'quant_manager', manager)
    result = asyncio.run(fn(task='generate', code='000001', codes=['600000', '000001'],
                            candidate_count=1000, persist_artifact=False, write_memory=False))
    assert result['success'] and result['data']['summary']['artifact_id'] == 'unit-id'
    action, params = calls[0]
    assert action == 'llm_factor_mining' and params['candidate_count'] == 24
    assert params['codes'] == ['600000', '000001'] and not params['persist_artifact']
    assert all(action != 'scheduler_run_now' for action, _ in calls)


def test_review_preserves_read_only_default_and_partial_failure(workflows, monkeypatch):
    async def review(strategy_id, **kwargs):
        assert strategy_id == 'S1'
        assert not kwargs['run_factory_once'] and not kwargs['run_runtime_cycle']
        return {'steps': [{'step': 'report', 'success': False}]}

    fn, _ = workflows['strategy_review_workflow']
    monkeypatch.setattr(inspect.getmodule(fn), 'build_strategy_review_workflow_payload', review)
    result = asyncio.run(fn(strategy_id='  S1 '))
    assert result['success'] and result['degraded']
    assert result['meta']['side_effect']['level'] == 'read_only'
    assert result['meta']['quality']['failed_steps'] == ['report']


@pytest.mark.parametrize('name', ['prediction_diagnosis_workflow', 'data_quality_workflow'])
def test_workflows_reject_empty_input(workflows, name):
    fn, _ = workflows[name]
    result = asyncio.run(fn())
    assert not result['success'] and result['error_code'] == 'PARAM_ERROR'
    assert result['meta']['side_effect']['level'] == 'read_only'


def test_workflow_artifact_distinguishes_missing_from_falsy_values(workflows, monkeypatch):
    async def lookup(artifact_id):
        return {'value': 0} if artifact_id == 'zero' else None

    fn, _ = workflows['ai_workflow_artifact']
    monkeypatch.setattr(inspect.getmodule(fn), 'get_artifact_async', lookup)
    missing = asyncio.run(fn('absent'))
    assert missing['error_code'] == 'NOT_FOUND' and not missing['success']
    found = asyncio.run(fn('zero'))
    assert found['success'] and found['data']['artifact'] == {'value': 0}

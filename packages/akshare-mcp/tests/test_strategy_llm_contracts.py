"""Contracts at the strategy provider boundary, including the shadow trade prompt."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from akshare_mcp.services.factor_llm_provider import FactorLLMProvider
from akshare_mcp.services.strategy_llm_provider import (
    StrategyLLMConfig,
    StrategyLLMProvider,
    StrategyLLMRequestError,
)


@pytest.mark.parametrize(('level', 'profile'), [(0, 'normal'), (1, 'compact'), (2, 'minimal')])
def test_llm_prompt_requires_trade_prediction_contract(level, profile):
    system, raw = StrategyLLMProvider._build_prompt(
        {}, {}, None, [], [], 3, research_task={'target_symbols': ['000001']}, compact_level=level,
    )
    prompt = json.loads(raw)
    assert prompt['prompt_profile'] == profile
    contract = prompt['output_contract']
    assert 'trade_prediction_contract' in contract['required_candidate_fields']
    assert contract['trade_prediction_contract_required_fields'] == [
        'stock_code', 'prediction_as_of', 'target_trading_date', 'direction',
        'confidence', 'horizon', 'evidence_refs',
    ]
    assert 'direction must be up|down|neutral' in system


@pytest.mark.parametrize('provider', [StrategyLLMProvider, FactorLLMProvider])
def test_stream_frames_preserve_multiline_text_errors_and_final_unterminated_event(provider):
    raw = (
        ': ping\r\nevent: response.output_text.delta\r\ndata: {"delta":\r\ndata: "收"}\r\n\r\n'
        'data: {"choices":[{"delta":{"content":[{"text":"盘"}],"reasoning_content":"!"}}]}\n\n'
        'data: not-json\n\nevent: response.output_text.done\ndata: {"text":"。"}\n\ndata: [DONE]'
    )
    delta, chat, bad, final, end = provider._parse_sse_events(raw)
    assert provider._parse_sse_events(': heartbeat\n\n') == []
    assert delta['data_raw'] == '{"delta":\n"收"}'
    assert provider._extract_stream_event_text(delta['payload'], event_name=delta['event']) == '收'
    assert provider._extract_stream_event_text(chat['payload']) == '盘!'
    assert bad == {'data_raw': 'not-json', 'event': None, 'payload': None}
    assert provider._extract_stream_event_text(final['payload'], event_name=final['event']) == '。'
    assert end == {'data_raw': '[DONE]', 'event': None, 'done': True}


def test_attempt_policy_distinguishes_overload_retry_hint_and_nonretryable_error():
    p = StrategyLLMProvider(StrategyLLMConfig())
    error = ValueError('busy')
    error.response = SimpleNamespace(status_code=429, headers={'Retry-After': ' 70 '})
    assert p._should_retry_request_error(error)
    assert p._retry_backoff_delay(1, error, base_delay=0.5) == 15.0
    error.response.headers.clear()
    assert p._retry_backoff_delay(2, error, base_delay=0.5) == 2.0
    error.response.status_code = 401
    assert not p._should_retry_request_error(error)


def test_disabled_stage_reports_typed_error_and_client_is_released_once():
    provider = StrategyLLMProvider(StrategyLLMConfig(enabled=False))
    calls = []

    class Client:
        async def aclose(self):
            calls.append('closed')

    async def exercise():
        assert await provider.generate_candidates() is None
        with pytest.raises(StrategyLLMRequestError) as caught:
            await provider.call_stage(stage_id='selection', input_data={}, system_prompt='')
        assert caught.value.metrics == {'stage_id': 'selection', 'status': 'disabled'}
        assert provider._client is None
        provider._client = Client()
        await provider.close()
        await provider.close()
        assert provider._client is None

    asyncio.run(exercise())
    assert calls == ['closed']

"""Loading sync commands first cannot disable the host's embedding service."""
import os
import subprocess
import sys


def test_sync_package_does_not_break_host_storage_hooks(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-B", "-c", """
from akshare_mcp.services.market_data_sync import factor_context
from akshare_mcp.storage import get_db
from aiask_quant_core.storage.runtime_hooks import get_text_embedding_service_factory
from akshare_mcp.runtime import configure_local_strategy_factory_runtime
assert get_text_embedding_service_factory() is None
configure_local_strategy_factory_runtime()
assert callable(get_text_embedding_service_factory())
"""],
        env={**os.environ, "HOME": str(tmp_path), "AIASK_RUNTIME_HOME": str(tmp_path),
             "AIASK_LOAD_PROJECT_ENV": "0"}, cwd=tmp_path, capture_output=True,
        text=True, timeout=45,
    )
    assert proc.returncode == 0, proc.stderr


def test_strategy_runtime_and_factor_provider_have_one_protocol_in_either_order(tmp_path):
    code = """
from importlib import import_module
import sys

for module in sys.argv[1:]:
    import_module('akshare_mcp.services.' + module)

from akshare_mcp.services import factor_llm_provider, strategy_llm
from akshare_mcp.services.strategy_llm import config, errors, provider, runtime

assert strategy_llm.StrategyLLMConfig is config.StrategyLLMConfig is provider.StrategyLLMConfig
assert strategy_llm.StrategyLLMRequestError is errors.StrategyLLMRequestError is runtime.StrategyLLMRequestError
factor = factor_llm_provider.FactorLLMProvider
strategy = strategy_llm.StrategyLLMProvider
assert strategy._parse_sse_events is factor._parse_sse_events
assert strategy._extract_stream_event_text.__func__ is factor._extract_stream_event_text.__func__
assert strategy._append_text_fragments.__func__ is factor._append_text_fragments.__func__
assert strategy._parse_response_payload is not factor._parse_response_payload
"""
    modules = ['strategy_llm.runtime', 'strategy_llm.provider', 'factor_llm_provider']
    for order in (modules, list(reversed(modules))):
        proc = subprocess.run(
            [sys.executable, '-B', '-c', code, *order],
            env={**os.environ, 'HOME': str(tmp_path), 'AIASK_RUNTIME_HOME': str(tmp_path),
                 'AIASK_LOAD_PROJECT_ENV': '0'}, cwd=tmp_path, capture_output=True,
            text=True, timeout=45,
        )
        assert proc.returncode == 0, proc.stderr

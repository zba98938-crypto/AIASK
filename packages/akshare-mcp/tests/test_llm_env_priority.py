from __future__ import annotations

import os

from akshare_mcp.env_loader import load_mcp_env
from akshare_mcp.services.factor_llm_provider import FactorLLMConfig
from akshare_mcp.services.strategy_llm import StrategyLLMConfig


def test_mcp_llm_env_file_overrides_process_env_without_overriding_non_llm(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "STRATEGY_LLM_ENABLED=1",
                "STRATEGY_LLM_MODEL=file-strategy-model",
                "STRATEGY_LLM_BASE_URL=https://file-strategy.example.test/v1",
                "STRATEGY_LLM_API_KEY=sk-file-strategy",
                "FACTOR_LLM_MODEL=file-factor-model",
                "FACTOR_LLM_BASE_URL=https://file-factor.example.test/v1",
                "FACTOR_LLM_API_KEY=sk-file-factor",
                "AKSHARE_MCP_SQLITE_PATH=file-shadow.sqlite3",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AKSHARE_MCP_ENV", str(env_file))
    # The test session sets AIASK_LOAD_PROJECT_ENV=0, under which a named file is ignored.
    monkeypatch.delenv("AIASK_LOAD_PROJECT_ENV", raising=False)
    monkeypatch.setenv("STRATEGY_LLM_MODEL", "process-strategy-model")
    monkeypatch.setenv("STRATEGY_LLM_BASE_URL", "https://process-strategy.example.test/v1")
    monkeypatch.setenv("STRATEGY_LLM_API_KEY", "sk-process-strategy")
    monkeypatch.setenv("FACTOR_LLM_MODEL", "process-factor-model")
    monkeypatch.setenv("FACTOR_LLM_BASE_URL", "https://process-factor.example.test/v1")
    monkeypatch.setenv("FACTOR_LLM_API_KEY", "sk-process-factor")
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", "process.sqlite3")

    load_mcp_env(override=False)
    strategy = StrategyLLMConfig.from_env()
    factor = FactorLLMConfig.from_env()

    assert strategy.enabled is True
    assert strategy.model == "file-strategy-model"
    assert strategy.base_url == "https://file-strategy.example.test/v1"
    assert strategy.api_key == "sk-file-strategy"
    assert factor.model == "file-factor-model"
    assert factor.base_url == "https://file-factor.example.test/v1"
    assert factor.api_key == "sk-file-factor"
    assert os.environ["AKSHARE_MCP_SQLITE_PATH"] == "process.sqlite3"


def test_strategy_llm_config_timeout_defaults_and_stage_fallbacks(monkeypatch) -> None:
    for key in tuple(os.environ):
        if key.startswith("STRATEGY_LLM_"):
            monkeypatch.delenv(key)
    defaults = StrategyLLMConfig.from_env()
    assert defaults.recent_timeout_minimal_streak == 3
    assert defaults.recent_timeout_cooldown_sec == 120.0
    assert defaults.recent_connectivity_minimal_streak == defaults.recent_timeout_minimal_streak
    assert defaults.recent_connectivity_cooldown_sec == defaults.recent_timeout_cooldown_sec

    monkeypatch.setenv("STRATEGY_LLM_RETRY_BACKOFF_SEC", "3.5")
    monkeypatch.setenv("STRATEGY_LLM_RECENT_TIMEOUT_COOLDOWN_SEC", "49")
    monkeypatch.setenv("STRATEGY_LLM_INITIAL_COMPACT_LEVEL", "9")
    monkeypatch.setenv("STRATEGY_LLM_REASONING_EFFORT", "  HIGH  ")
    config = StrategyLLMConfig.from_env()
    assert config.stage_retry_backoff_sec == 3.5
    assert config.recent_connectivity_cooldown_sec == 49.0
    assert config.initial_compact_level == 2
    assert config.reasoning_effort == "high"

    monkeypatch.setenv("STRATEGY_LLM_STAGE_RETRY_BACKOFF_SEC", "0")
    monkeypatch.setenv("STRATEGY_LLM_RECENT_CONNECTIVITY_COOLDOWN_SEC", "0")
    explicit = StrategyLLMConfig.from_env()
    assert explicit.stage_retry_backoff_sec == 0.0
    assert explicit.recent_connectivity_cooldown_sec == 0.0

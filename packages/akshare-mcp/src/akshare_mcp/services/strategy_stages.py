"""阶段定义注册及结果校验入口。"""
from __future__ import annotations

import logging
from typing import Any, Optional

from .strategy_generation.definitions import (
    EXTENDED_THEME_LIBRARY as EXTENDED_THEME_LIBRARY,
    StageDefinition,
    StageResult as StageResult,
    _PROMPT_EVENT_RECOGNITION,
    _PROMPT_EXPOSURE_MAPPING,
    _PROMPT_MARKET_CONFIRMATION,
    _PROMPT_STRATEGY_GENERATION,
    _PROMPT_THEME_PROPAGATION,
)
from .strategy_generation.fallback import _fallback_strategy_generation
from .strategy_generation.market_fallbacks import (
    _fallback_event_recognition,
    _fallback_exposure_mapping,
    _fallback_market_confirmation,
    _fallback_theme_propagation,
)
from .strategy_generation.validation import _VALIDATORS

logger = logging.getLogger(__name__)


def _build_stage_definitions() -> dict[str, StageDefinition]:
    """构建 5 个 Stage 的定义。"""
    from strategy_factory.api.constants import (
        PIPELINE_STAGE_MAX_TOKENS,
        PIPELINE_STAGE_TEMPERATURE,
    )

    return {
        "event_recognition": StageDefinition(
            stage_id="event_recognition",
            system_prompt=_PROMPT_EVENT_RECOGNITION,
            max_tokens=PIPELINE_STAGE_MAX_TOKENS.get("event_recognition", 600),
            temperature=PIPELINE_STAGE_TEMPERATURE.get("event_recognition", 0.2),
            required_output_keys=["events"],
            fallback_fn=_fallback_event_recognition,
        ),
        "theme_propagation": StageDefinition(
            stage_id="theme_propagation",
            system_prompt=_PROMPT_THEME_PROPAGATION,
            max_tokens=PIPELINE_STAGE_MAX_TOKENS.get("theme_propagation", 400),
            temperature=PIPELINE_STAGE_TEMPERATURE.get("theme_propagation", 0.2),
            required_output_keys=["themes"],
            fallback_fn=_fallback_theme_propagation,
        ),
        "exposure_mapping": StageDefinition(
            stage_id="exposure_mapping",
            system_prompt=_PROMPT_EXPOSURE_MAPPING,
            max_tokens=PIPELINE_STAGE_MAX_TOKENS.get("exposure_mapping", 500),
            temperature=PIPELINE_STAGE_TEMPERATURE.get("exposure_mapping", 0.25),
            required_output_keys=["exposures"],
            fallback_fn=_fallback_exposure_mapping,
        ),
        "market_confirmation": StageDefinition(
            stage_id="market_confirmation",
            system_prompt=_PROMPT_MARKET_CONFIRMATION,
            max_tokens=PIPELINE_STAGE_MAX_TOKENS.get("market_confirmation", 500),
            temperature=PIPELINE_STAGE_TEMPERATURE.get("market_confirmation", 0.15),
            required_output_keys=["confirmations"],
            fallback_fn=_fallback_market_confirmation,
        ),
        "strategy_generation": StageDefinition(
            stage_id="strategy_generation",
            system_prompt=_PROMPT_STRATEGY_GENERATION,
            max_tokens=PIPELINE_STAGE_MAX_TOKENS.get("strategy_generation", 800),
            temperature=PIPELINE_STAGE_TEMPERATURE.get("strategy_generation", 0.3),
            required_output_keys=["candidates"],
            fallback_fn=_fallback_strategy_generation,
        ),
    }


# 惰性初始化的全局注册表
_stage_registry: Optional[dict[str, StageDefinition]] = None


def get_stage_registry() -> dict[str, StageDefinition]:
    global _stage_registry
    if _stage_registry is None:
        _stage_registry = _build_stage_definitions()
    return _stage_registry


def validate_stage_output(stage_id: str, output: dict[str, Any]) -> bool:
    """验证阶段输出是否合法。"""
    validator = _VALIDATORS.get(stage_id)
    if validator is None:
        return True
    try:
        return validator(output)
    except Exception as _swallowed:
        logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        return False


# Pipeline 阶段执行顺序
STAGE_ORDER: list[str] = [
    "event_recognition",
    "theme_propagation",
    "exposure_mapping",
    "market_confirmation",
    "strategy_generation",
]

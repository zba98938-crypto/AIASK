"""Check the durable intent allowlist and redact every domain result before returning it."""

from __future__ import annotations

from typing import Any

from ..intents import ALLOWED_ACTIONS
from .actions.browser import _execute_browser
from .actions.common import _public_desktop_result
from .actions.execution import _execute_code, _execute_process, _execute_terminal
from .actions.factory import (
    _execute_data_sync,
    _execute_factor_factory,
    _execute_incubation_factory,
    factor_factory_status,
)
from .actions.file import _execute_file
from .actions.financial import _execute_financial_manager
from .actions.gateway import _execute_discord, _execute_feishu_drive, _execute_gateway, _execute_homeassistant, _execute_webhook
from .actions.mcp import _execute_acp, _execute_mcp
from .actions.plugins import _execute_plugin
from .actions.skills import _execute_skill, _execute_skill_pack
from .actions.state import _execute_job, _execute_learning, _execute_memory, _execute_rl
from .actions.stock_radar import _execute_stock_radar

__all__ = ["execute_confirmed_action", "factor_factory_status"]


def _confirmed_action_allowed(target_tool: str, action: str) -> bool:
    return any(
        target.get("tool") == target_tool and target.get("action") == action
        for target in ALLOWED_ACTIONS.values()
    )


def _confirmed_scope_blocked(target_tool: str, action: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": target_tool,
            "target_action": action,
            "params": dict(params or {}),
            "detail": "Confirmed action execution is restricted to the ActionIntent allowlist.",
        },
        "error": "confirmed action execution is outside the ActionIntent allowlist",
        "error_code": "CONFIRMED_ACTION_SCOPE_BLOCKED",
        "meta": {
            "side_effect": {
                "level": "stateful",
                "target": f"{target_tool}.{action}".strip(".") or "confirmed_action",
                "confirmation_required": True,
                "idempotent": False,
            },
            "action_intent_guard": {
                "blocked": True,
                "reason": "confirmed_action_scope_mismatch",
            },
        },
    }


async def _dispatch(
    tool: str, action: str, payload: dict[str, Any], *, runtime: Any | None
) -> dict[str, Any]:
    if tool == "strategy_manager":
        from .strategy_factory import execute_confirmed_action as execute_strategy_action

        return await execute_strategy_action(action, payload)
    if tool == "factory_control":
        from ..factory_dispatcher import dispatch_factory_run

        return await dispatch_factory_run(payload)

    runtime_handlers = {
        "browser": _execute_browser,
        "terminal": _execute_terminal,
        "process": _execute_process,
        "code": _execute_code,
    }
    if tool in runtime_handlers:
        return await runtime_handlers[tool](action, payload, runtime=runtime)

    handlers = {
        "data_sync": _execute_data_sync,
        "factor_factory": _execute_factor_factory,
        "incubation_factory": _execute_incubation_factory,
        "stock_radar": _execute_stock_radar,
        "gateway": _execute_gateway,
        "webhook": _execute_webhook,
        "feishu_drive": _execute_feishu_drive,
        "discord": _execute_discord,
        "homeassistant": _execute_homeassistant,
        "skill": _execute_skill,
        "skill_pack": _execute_skill_pack,
        "plugin": _execute_plugin,
        "acp": _execute_acp,
        "mcp": _execute_mcp,
        "memory": _execute_memory,
        "learning": _execute_learning,
        "rl": _execute_rl,
        "job": _execute_job,
        "file": _execute_file,
        "financial_manager": _execute_financial_manager,
    }
    if tool in handlers:
        return await handlers[tool](action, payload)
    return {
        "success": False,
        "data": {
            "target_tool": tool,
            "target_action": action,
            "detail": "No confirmed-action executor is registered for this target.",
        },
        "error": f"unsupported confirmed action target: {tool}",
        "error_code": "UNSUPPORTED_INTENT_TARGET",
    }


async def execute_confirmed_action(
    target_tool: str,
    action: str,
    params: dict[str, Any] | None = None,
    *,
    runtime: Any | None = None,
) -> dict[str, Any]:
    normalized_tool = str(target_tool or "").strip()
    normalized_action = str(action or "").strip()
    payload = dict(params or {})
    if not _confirmed_action_allowed(normalized_tool, normalized_action):
        result = _confirmed_scope_blocked(normalized_tool, normalized_action, payload)
    else:
        result = await _dispatch(normalized_tool, normalized_action, payload, runtime=runtime)
    return _public_desktop_result(result)

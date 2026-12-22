from __future__ import annotations

from typing import Any

from ..control_context import control_context_active
from ..numeric import bounded_int
from ..rl_atropos import RLAtroposManager

from .actions import ActionGuards, _envelope


def build_training_handlers(
    *,
    rl: RLAtroposManager,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def rl_list_environments(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data=rl.list_environments(), tool_name="agent_rl_list_environments")

    async def rl_select_environment(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if not control_context_active():
                return guards.stateful(
                    tool_name="agent_rl_select_environment",
                    action="rl.select_environment",
                    params=dict(arguments or {}),
                    level="stateful",
                    target=str(arguments.get("environment") or "rl_environment"),
                    rationale=str(arguments.get("rationale") or "Selecting the RL environment changes durable training state and requires ActionIntent confirmation."),
                    error="RL environment selection requires ActionIntent confirmation",
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            return _envelope(True, data=rl.select_environment(str(arguments.get("environment") or "")), tool_name="agent_rl_select_environment", level="stateful", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_rl_select_environment", level="stateful", idempotent=False)

    async def rl_get_config(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data=rl.current_config(), tool_name="agent_rl_get_config")

    async def rl_edit_config(arguments: dict[str, Any]) -> dict[str, Any]:
        if not control_context_active():
            return guards.stateful(
                tool_name="agent_rl_edit_config",
                action="rl.edit_config",
                params=dict(arguments or {}),
                level="stateful",
                target="rl_config",
                rationale=str(arguments.get("rationale") or "Editing RL configuration changes durable training state and requires ActionIntent confirmation."),
                error="RL configuration edit requires ActionIntent confirmation",
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        return _envelope(True, data=rl.edit_config(dict(arguments.get("config") or arguments.get("patch") or {})), tool_name="agent_rl_edit_config", level="stateful", idempotent=False)

    async def rl_start_training(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_rl_start_training"
        try:
            if not control_context_active():
                return guards.stateful(
                    tool_name=tool,
                    action="rl.start_training",
                    params=dict(arguments or {}),
                    level="process_execution",
                    target=str(arguments.get("environment") or "rl_training"),
                    rationale=str(arguments.get("rationale") or "Starting RL training can launch external processes and requires ActionIntent confirmation."),
                    error="RL training start requires ActionIntent confirmation",
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            data = rl.start_training(environment=arguments.get("environment"), config_patch=dict(arguments.get("config") or {}))
            success = bool(data.get("started", True)) and data.get("configured", True) is not False
            return _envelope(success, data=data, error=None if success else "RL training credentials are not configured", tool_name=tool, level="process_execution", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="process_execution", idempotent=False)

    async def rl_check_status(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return _envelope(True, data={"run": rl.check_status(str(arguments.get("run_id") or ""))}, tool_name="agent_rl_check_status")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_rl_check_status")

    async def rl_stop_training(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if not control_context_active():
                return guards.stateful(
                    tool_name="agent_rl_stop_training",
                    action="rl.stop_training",
                    params=dict(arguments or {}),
                    level="process_control",
                    target=str(arguments.get("run_id") or "rl_run"),
                    rationale=str(arguments.get("rationale") or "Stopping RL training controls a managed process and requires ActionIntent confirmation."),
                    error="RL training stop requires ActionIntent confirmation",
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            return _envelope(True, data={"run": rl.stop_training(str(arguments.get("run_id") or ""))}, tool_name="agent_rl_stop_training", level="process_control", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_rl_stop_training", level="process_control", idempotent=False)

    async def rl_get_results(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return _envelope(True, data=rl.results(str(arguments.get("run_id") or "")), tool_name="agent_rl_get_results")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_rl_get_results")

    async def rl_list_runs(arguments: dict[str, Any]) -> dict[str, Any]:
        return _envelope(
            True,
            data={"runs": rl.list_runs(limit=bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=1000))},
            tool_name="agent_rl_list_runs",
        )

    async def rl_test_inference(arguments: dict[str, Any]) -> dict[str, Any]:
        if not control_context_active():
            return guards.stateful(
                tool_name="agent_rl_test_inference",
                action="rl.test_inference",
                params=dict(arguments or {}),
                level="external_generation",
                target="rl_inference",
                rationale=str(arguments.get("rationale") or "RL inference tests can call an external generation endpoint and require ActionIntent confirmation."),
                error="RL inference test requires ActionIntent confirmation",
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        return _envelope(True, data=rl.test_inference(str(arguments.get("prompt") or "")), tool_name="agent_rl_test_inference", level="external_generation", idempotent=False)

    return {
        "agent_rl_list_environments": rl_list_environments,
        "agent_rl_select_environment": rl_select_environment,
        "agent_rl_get_config": rl_get_config,
        "agent_rl_edit_config": rl_edit_config,
        "agent_rl_start_training": rl_start_training,
        "agent_rl_check_status": rl_check_status,
        "agent_rl_stop_training": rl_stop_training,
        "agent_rl_get_results": rl_get_results,
        "agent_rl_list_runs": rl_list_runs,
        "agent_rl_test_inference": rl_test_inference,
    }

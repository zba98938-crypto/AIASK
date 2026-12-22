from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..intents import ActionIntentStore, public_intent
from ..numeric import bounded_int


def _envelope(
    success: bool,
    *,
    data: Any = None,
    error: str | None = None,
    tool_name: str,
    level: str = "read_only",
    target: str | None = None,
    idempotent: bool = True,
) -> dict[str, Any]:
    return {
        "success": bool(success),
        "data": data,
        "error": error,
        "meta": {
            "trace_id": f"aiask-agent:{tool_name}:{int(time.time() * 1000)}:{uuid4().hex[:8]}",
            "source_chain": ["aiask_agent.native_capabilities"],
            "side_effect": {
                "level": level,
                "target": target or tool_name,
                "confirmation_required": False,
                "idempotent": idempotent,
            },
        },
    }


def _control_context_required_envelope(
    *,
    tool_name: str,
    action: str,
    level: str,
    target: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    message = reason or f"{tool_name} {action} requires a local control-token route."
    payload = _envelope(
        False,
        data={
            "control_context_required": True,
            "action_intent_required": False,
            "executed": False,
            "action": action,
            "reason": message,
        },
        error=message,
        tool_name=tool_name,
        level=level,
        target=target or action,
        idempotent=False,
    )
    payload["error_code"] = "CONTROL_CONTEXT_REQUIRED"
    payload["meta"]["side_effect"]["confirmation_required"] = True
    payload["meta"]["control_context_required"] = True
    return payload


@dataclass(frozen=True, slots=True)
class ActionGuards:
    """Record intent requests in the caller's store without executing them."""

    intents: ActionIntentStore
    state_path: Path

    def require(
        self,
        *,
        tool_name: str,
        action: str,
        params: dict[str, Any],
        rationale: str,
        error: str,
        level: str,
        target: str | None = None,
        ttl_seconds: Any = None,
    ) -> dict[str, Any]:
        intent = self.intents.create(
            action=action,
            params=dict(params or {}),
            user_id=params.get("user_id"),
            rationale=rationale,
            ttl_seconds=bounded_int(ttl_seconds, default=86400, minimum=60, maximum=604800),
        )
        intent_id = str(intent.get("intent_id") or "")
        payload = _envelope(
            False,
            data={
                "required_tool": "agent_action_intent_get",
                "required_confirmation_endpoint": f"/intents/{intent_id}/confirm",
                "intent": public_intent(intent),
                "action_intent_required": True,
                "executed": False,
            },
            error=error,
            tool_name=tool_name,
            level=level,
            target=target or action,
            idempotent=False,
        )
        payload["error_code"] = "ACTION_INTENT_REQUIRED"
        payload["meta"]["side_effect"]["confirmation_required"] = True
        payload["meta"]["action_intent_required"] = True
        return payload

    def external(
        self,
        *,
        tool_name: str,
        action: str,
        params: dict[str, Any],
        rationale: str,
        target: str | None = None,
        ttl_seconds: Any = None,
    ) -> dict[str, Any]:
        return self.require(
            tool_name=tool_name,
            action=action,
            params=params,
            rationale=rationale,
            error="external message delivery requires ActionIntent confirmation",
            level="external_message",
            target=target,
            ttl_seconds=ttl_seconds,
        )

    def capability(
        self,
        *,
        tool_name: str,
        action: str,
        params: dict[str, Any],
        level: str,
        target: str | None = None,
        ttl_seconds: Any = None,
    ) -> dict[str, Any]:
        return self.require(
            tool_name=tool_name,
            action=action,
            params=params,
            rationale=str(params.get("rationale") or f"{tool_name} {action} requires ActionIntent confirmation."),
            error="capability management requires ActionIntent confirmation",
            level=level,
            target=target or action,
            ttl_seconds=ttl_seconds,
        )

    def stateful(
        self,
        *,
        tool_name: str,
        action: str,
        params: dict[str, Any],
        level: str,
        target: str | None = None,
        rationale: str | None = None,
        error: str | None = None,
        ttl_seconds: Any = None,
    ) -> dict[str, Any]:
        return self.require(
            tool_name=tool_name,
            action=action,
            params={**dict(params or {}), "_state_path": str(self.state_path)},
            rationale=str(rationale or params.get("rationale") or f"{tool_name} {action} requires ActionIntent confirmation."),
            error=str(error or "stateful tool action requires ActionIntent confirmation"),
            level=level,
            target=target or action,
            ttl_seconds=ttl_seconds,
        )

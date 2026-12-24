from __future__ import annotations

from typing import Any

from ..control_context import control_context_active
from ..learning_loop import LearningLoop
from ..numeric import bounded_int

from .actions import ActionGuards, _envelope


def build_learning_handlers(
    *,
    learning: LearningLoop,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def learning_status(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data=learning.status(), tool_name="agent_learning_status", level="read_only")

    async def learning_review(arguments: dict[str, Any]) -> dict[str, Any]:
        return _envelope(
            True,
            data={
                "proposals": learning.review(
                    status=arguments.get("status"),
                    limit=bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=1000),
                )
            },
            tool_name="agent_learning_review",
            level="read_only",
        )

    async def learning_apply(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_learning_apply"
        try:
            if not control_context_active():
                return guards.stateful(
                    tool_name=tool,
                    action="learning.apply",
                    params=dict(arguments or {}),
                    level="filesystem_write",
                    target=str(arguments.get("proposal_id") or "learning_proposal"),
                    rationale=str(arguments.get("rationale") or "Applying learning proposals can write skills or memory and requires ActionIntent confirmation."),
                    error="learning proposal application requires ActionIntent confirmation",
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            data = {"proposal": learning.apply(str(arguments.get("proposal_id") or ""))}
            return _envelope(True, data=data, tool_name=tool, level="filesystem_write", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    async def skill_reflect(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_skill_reflect"
        try:
            if not control_context_active():
                return guards.stateful(
                    tool_name=tool,
                    action="learning.reflect_skill",
                    params=dict(arguments or {}),
                    level="stateful",
                    target=str(arguments.get("name") or "skill_reflection"),
                    rationale=str(arguments.get("rationale") or "Skill reflection creates a durable learning proposal and requires ActionIntent confirmation."),
                    error="skill reflection requires ActionIntent confirmation",
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            data = {"proposal": learning.reflect_skill(name=str(arguments.get("name") or ""), observation=str(arguments.get("observation") or ""))}
            return _envelope(True, data=data, tool_name=tool, level="stateful", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    return {
        "agent_learning_status": learning_status,
        "agent_learning_review": learning_review,
        "agent_learning_apply": learning_apply,
        "agent_skill_reflect": skill_reflect,
    }

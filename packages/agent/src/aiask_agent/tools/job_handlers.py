"""Job and cron handlers requiring confirmation or a local control context."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..control_context import control_context_active
from ..intents import ActionIntentStore, public_intent
from ..scheduler import AgentJobStore
from ..sessions.store import AgentSessionStore
from .execution import aiask_envelope


def _control_context_required(
    *,
    tool_name: str,
    action: str,
    level: str,
    target: str | None = None,
) -> dict[str, Any]:
    message = f"{tool_name} {action} requires a local control-token route."
    return aiask_envelope(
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
        source_chain=["aiask_agent.scheduler"],
        side_effect={
            "level": level,
            "target": target or action,
            "confirmation_required": True,
            "idempotent": False,
        },
        error_code="CONTROL_CONTEXT_REQUIRED",
    )



@dataclass(frozen=True, slots=True)
class JobHandlers:
    intents: ActionIntentStore
    sessions: AgentSessionStore
    jobs: AgentJobStore

    def _job_action_intent_required(
        self,
        *,
        tool_name: str,
        action: str,
        arguments: dict[str, Any],
        level: str = "stateful",
        target: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        intent = self.intents.create(
            action=f"job.{action}",
            params={**dict(arguments or {}), "_state_path": str(self.sessions.path)},
            user_id=arguments.get("user_id"),
            rationale=arguments.get("rationale") or f"{tool_name} {action} requires ActionIntent confirmation.",
            ttl_seconds=int(arguments.get("ttl_seconds") or 86400),
        )
        intent_id = str(intent.get("intent_id") or "")
        return aiask_envelope(
            False,
            data={
                "required_tool": "agent_action_intent_get",
                "required_confirmation_endpoint": f"/intents/{intent_id}/confirm",
                "intent": public_intent(intent),
                "action_intent_required": True,
                "executed": False,
            },
            error=error or "background job mutation requires ActionIntent confirmation",
            tool_name=tool_name,
            source_chain=["aiask_agent.scheduler", "aiask_agent.intents"],
            side_effect={
                "level": level,
                "target": target or arguments.get("job_id") or arguments.get("name") or "job",
                "confirmation_required": True,
                "idempotent": False,
            },
            error_code="ACTION_INTENT_REQUIRED",
        )

    async def job_create(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if not control_context_active():
                return self._job_action_intent_required(
                    tool_name="agent_job_create",
                    action="create",
                    arguments=arguments,
                    target=str(arguments.get("name") or "job"),
                )
            job = self.jobs.create(
                name=str(arguments.get("name") or ""),
                prompt=str(arguments.get("prompt") or ""),
                schedule=arguments.get("schedule"),
                interval_seconds=arguments.get("interval_seconds"),
                toolset=str(arguments.get("toolset") or "finance_safe"),
                enabled=bool(arguments.get("enabled", True)),
            )
            return aiask_envelope(
                True,
                data={"job": job},
                error=None,
                tool_name="agent_job_create",
                source_chain=["aiask_agent.scheduler"],
                side_effect={
                    "level": "stateful",
                    "target": job["job_id"],
                    "confirmation_required": False,
                    "idempotent": False,
                },
            )
        except Exception as exc:
            return aiask_envelope(
                False,
                data=None,
                error=str(exc),
                tool_name="agent_job_create",
                source_chain=["aiask_agent.scheduler"],
                error_code="JOB_CREATE_FAILED",
            )

    async def job_list(self, _: dict[str, Any]) -> dict[str, Any]:
        return aiask_envelope(
            True,
            data={"jobs": self.jobs.list()},
            error=None,
            tool_name="agent_job_list",
            source_chain=["aiask_agent.scheduler"],
        )

    async def job_run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not control_context_active():
            return _control_context_required(
                tool_name="agent_job_run",
                action="job.run",
                level="subrun",
                target=str(arguments.get("job_id") or "job"),
            )
        return aiask_envelope(
            False,
            data=None,
            error="job execution requires an attached AgentRuntime",
            tool_name="agent_job_run",
            source_chain=["aiask_agent.scheduler"],
            error_code="RUNTIME_NOT_ATTACHED",
        )

    async def cronjob(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            if action == "list":
                data = {"jobs": self.jobs.list()}
            elif action == "trigger":
                return await self.job_run(arguments)
            elif action in {"create", "pause", "resume", "update", "remove"} and not control_context_active():
                return self._job_action_intent_required(
                    tool_name="agent_cronjob",
                    action=action,
                    arguments=arguments,
                    target=str(arguments.get("job_id") or arguments.get("name") or "cronjob"),
                )
            elif action == "create":
                data = {
                    "job": self.jobs.create(
                        name=str(arguments.get("name") or ""),
                        prompt=str(arguments.get("prompt") or ""),
                        schedule=arguments.get("schedule"),
                        interval_seconds=arguments.get("interval_seconds"),
                        toolset=str(arguments.get("toolset") or "finance_safe"),
                        enabled=bool(arguments.get("enabled", True)),
                        payload={
                            "script": arguments.get("script"),
                            "skills": list(arguments.get("skills") or []),
                            "silent_pattern": arguments.get("silent_pattern"),
                        },
                    )
                }
            elif action in {"pause", "resume"}:
                data = {"job": self.jobs.update(str(arguments.get("job_id") or ""), enabled=action == "resume")}
            elif action == "update":
                data = {"job": self.jobs.update(str(arguments.get("job_id") or ""), **{k: v for k, v in arguments.items() if k in {"name", "prompt", "schedule", "interval_seconds", "toolset", "enabled"}})}
            elif action == "remove":
                data = {"deleted": self.jobs.delete(str(arguments.get("job_id") or ""))}
            else:
                raise ValueError(f"unsupported cronjob action: {action}")
            return aiask_envelope(
                True,
                data=data,
                error=None,
                tool_name="agent_cronjob",
                source_chain=["aiask_agent.scheduler"],
                side_effect={
                    "level": "stateful" if action != "list" else "read_only",
                    "target": arguments.get("job_id") or arguments.get("name") or "cronjob",
                    "confirmation_required": False,
                    "idempotent": False,
                },
            )
        except Exception as exc:
            return aiask_envelope(
                False,
                data=None,
                error=str(exc),
                tool_name="agent_cronjob",
                source_chain=["aiask_agent.scheduler"],
                error_code="CRONJOB_FAILED",
            )

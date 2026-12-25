"""Memory, learning, reinforcement training and scheduled jobs in the caller's state store."""

from __future__ import annotations

from typing import Any

from .common import _execution_failed, _state_path_from_payload


async def _execute_memory(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        if action != "save":
            raise ValueError(f"unsupported memory action: {action}")
        payload = dict(params or {})
        state_path = _state_path_from_payload(payload)
        from ...sessions.memory_providers import MemoryProviderManager

        data = {"memory": MemoryProviderManager(path=state_path).save(payload)}
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="memory")


async def _execute_learning(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        state_path = _state_path_from_payload(payload)
        from ...learning_loop import LearningLoop
        from ...sessions.store import AgentSessionStore

        session_store = AgentSessionStore(state_path)
        learning = LearningLoop(session_store=session_store, state_path=state_path)
        if action == "apply":
            data = {"proposal": learning.apply(str(payload.get("proposal_id") or ""))}
        elif action == "reflect_skill":
            data = {
                "proposal": learning.reflect_skill(
                    name=str(payload.get("name") or ""),
                    observation=str(payload.get("observation") or ""),
                )
            }
        else:
            raise ValueError(f"unsupported learning action: {action}")
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="learning")


async def _execute_rl(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        state_path = _state_path_from_payload(payload)
        from ...rl_atropos import RLAtroposManager

        rl = RLAtroposManager(state_path)
        if action == "select_environment":
            data = rl.select_environment(str(payload.get("environment") or ""))
            success = True
        elif action == "edit_config":
            data = rl.edit_config(dict(payload.get("config") or payload.get("patch") or {}))
            success = True
        elif action == "start_training":
            data = rl.start_training(
                environment=payload.get("environment"),
                config_patch=dict(payload.get("config") or {}),
            )
            success = bool(data.get("started", True)) and data.get("configured", True) is not False
        elif action == "stop_training":
            data = {"run": rl.stop_training(str(payload.get("run_id") or ""))}
            success = True
        elif action == "test_inference":
            data = rl.test_inference(str(payload.get("prompt") or ""))
            success = True
        else:
            raise ValueError(f"unsupported RL action: {action}")
        return {
            "success": success,
            "data": data,
            "error": None if success else "RL training credentials are not configured",
        }
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="rl")


async def _execute_job(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        state_path = _state_path_from_payload(payload)
        from ...scheduler import AgentJobStore

        jobs = AgentJobStore(state_path)
        if action == "create":
            data = {
                "job": jobs.create(
                    name=str(payload.get("name") or ""),
                    prompt=str(payload.get("prompt") or ""),
                    schedule=payload.get("schedule"),
                    interval_seconds=payload.get("interval_seconds"),
                    toolset=str(payload.get("toolset") or "finance_safe"),
                    enabled=bool(payload.get("enabled", True)),
                    payload={
                        "script": payload.get("script"),
                        "skills": list(payload.get("skills") or []),
                        "silent_pattern": payload.get("silent_pattern"),
                    },
                )
            }
        elif action in {"pause", "resume"}:
            job = jobs.update(str(payload.get("job_id") or ""), enabled=action == "resume")
            if job is None:
                raise FileNotFoundError(f"job not found: {payload.get('job_id') or ''}")
            data = {"job": job}
        elif action == "update":
            job = jobs.update(
                str(payload.get("job_id") or ""),
                **{
                    key: value
                    for key, value in payload.items()
                    if key in {"name", "prompt", "schedule", "interval_seconds", "toolset", "enabled", "payload"}
                },
            )
            if job is None:
                raise FileNotFoundError(f"job not found: {payload.get('job_id') or ''}")
            data = {"job": job}
        elif action == "remove":
            deleted = jobs.delete(str(payload.get("job_id") or ""))
            if not deleted:
                raise FileNotFoundError(f"job not found: {payload.get('job_id') or ''}")
            data = {"deleted": deleted}
        else:
            raise ValueError(f"unsupported job action: {action}")
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="job")

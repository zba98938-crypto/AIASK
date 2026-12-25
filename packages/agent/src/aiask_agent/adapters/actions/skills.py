"""Skill store and skill pack mutations."""

from __future__ import annotations

from typing import Any

from ...capabilities.skill_store import SkillStore
from ...capabilities.utils import _safe_slug
from ...skill_packs import SkillPackManager
from .common import _execution_failed


async def _execute_skill(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        skills = SkillStore()
        if action == "save":
            data = {
                "skill": skills.save(
                    str(payload.get("name") or ""),
                    str(payload.get("content") or ""),
                    description=payload.get("description"),
                )
            }
        elif action in {"install", "update"}:
            content = str(payload.get("content") or "").strip()
            if not content:
                name = str(payload.get("name") or "skill").strip() or "skill"
                description = str(
                    payload.get("description")
                    or f"Runtime skill registered from {payload.get('path') or 'Agent API'}."
                ).strip()
                content = f"---\ndescription: {description}\n---\n\n# {name}\n"
            data = {
                "skill": skills.save(
                    str(payload.get("name") or ""),
                    content,
                    description=payload.get("description"),
                )
            }
        elif action == "uninstall":
            name = _safe_slug(str(payload.get("name") or ""))
            path = skills.root / name
            archived = skills.archive(name, reason="uninstall") if path.exists() else None
            data = {"name": name, "deleted": bool(path.exists() or archived), "archived": archived}
        elif action == "pin":
            data = {"skill": skills.pin(str(payload.get("name") or ""), True)}
        elif action == "unpin":
            data = {"skill": skills.pin(str(payload.get("name") or ""), False)}
        elif action == "set_enabled":
            data = {"skill": skills.set_enabled(str(payload.get("name") or ""), bool(payload.get("enabled", True)))}
        elif action == "archive":
            data = {"skill": skills.archive(str(payload.get("name") or ""), reason=payload.get("reason"))}
        elif action == "restore":
            data = {"skill": skills.restore(str(payload.get("name") or ""))}
        elif action == "rollback":
            data = {"rollback": skills.rollback(str(payload.get("backup_id") or "").strip() or None)}
        elif action == "snapshot":
            data = {"skills": skills.list(), "root": str(skills.root)}
            if bool(payload.get("create_backup")):
                data["backup"] = skills.backup(reason=str(payload.get("reason") or "snapshot"))
        elif action == "install_finance_templates":
            data = skills.install_finance_templates(overwrite=bool(payload.get("overwrite")))
        else:
            raise ValueError(f"unsupported skill action: {action}")
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="skill")


async def _execute_skill_pack(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        if action != "install":
            raise ValueError(f"unsupported skill pack action: {action}")
        manager = SkillPackManager(skill_store=SkillStore())
        data = manager.install(
            str(payload.get("pack") or payload.get("name") or ""),
            overwrite=bool(payload.get("overwrite")),
        )
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="skill_pack")

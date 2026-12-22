from __future__ import annotations

import json
from typing import Any

from ..control_context import control_context_active
from ..numeric import bounded_int

from .actions import ActionGuards, _envelope
from .skill_store import SkillStore
from .utils import _safe_slug


def build_skills_handlers(
    *,
    skills: SkillStore,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def skill_list(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data={"skills": skills.list()}, tool_name="agent_skill_list")

    async def skill_view(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return _envelope(
                True,
                data={
                    "skill": skills.view(
                        str(arguments.get("name") or ""),
                        max_chars=bounded_int(arguments.get("max_chars"), default=50000, minimum=1, maximum=200000),
                    )
                },
                tool_name="agent_skill_view",
                level="read_only",
                target=str(arguments.get("name") or ""),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_skill_view", level="read_only")

    async def skill_save(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if not control_context_active():
                return guards.capability(
                    tool_name="agent_skill_save",
                    action="skill.save",
                    params=dict(arguments or {}),
                    level="filesystem_write",
                    target=str(arguments.get("name") or "skill"),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            item = skills.save(
                str(arguments.get("name") or ""),
                str(arguments.get("content") or ""),
                description=arguments.get("description"),
            )
            return _envelope(
                True,
                data={"skill": item},
                tool_name="agent_skill_save",
                level="filesystem_write",
                target=item["path"],
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_skill_save", level="filesystem_write", idempotent=False)

    async def skill_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_skill_manage"
        action = str(arguments.get("action") or "search").strip().lower()
        try:
            mutating_actions = {
                "install",
                "update",
                "uninstall",
                "pin",
                "unpin",
                "set_enabled",
                "archive",
                "restore",
                "rollback",
                "install_finance_templates",
            }
            if action in mutating_actions or (action == "snapshot" and bool(arguments.get("create_backup"))):
                level = "stateful" if action in {"pin", "unpin", "set_enabled"} else "filesystem_write"
                if not control_context_active():
                    return guards.capability(
                        tool_name=tool,
                        action=f"skill.{action}",
                        params=dict(arguments or {}),
                        level=level,
                        target=str(arguments.get("name") or arguments.get("backup_id") or "skills"),
                        ttl_seconds=arguments.get("ttl_seconds"),
                    )
            if action == "search":
                query = str(arguments.get("query") or "").lower()
                data = {"skills": [item for item in skills.list() if not query or query in json.dumps(item, ensure_ascii=False).lower()]}
                level = "read_only"
            elif action in {"install", "update"}:
                content = str(arguments.get("content") or "").strip()
                if not content:
                    name = str(arguments.get("name") or "skill").strip() or "skill"
                    description = str(arguments.get("description") or f"Runtime skill registered from {arguments.get('path') or 'Agent API'}.").strip()
                    content = f"---\ndescription: {description}\n---\n\n# {name}\n"
                item = skills.save(
                    str(arguments.get("name") or ""),
                    content,
                    description=arguments.get("description"),
                )
                data = {"skill": item}
                level = "filesystem_write"
            elif action == "uninstall":
                name = _safe_slug(str(arguments.get("name") or ""))
                path = skills.root / name
                archived = skills.archive(name, reason="uninstall") if path.exists() else None
                data = {"name": name, "deleted": bool(path.exists() or archived), "archived": archived}
                level = "filesystem_write"
            elif action == "audit":
                data = skills.audit(dry_run=bool(arguments.get("dry_run", True)))
                level = "read_only"
            elif action == "snapshot":
                data = {"skills": skills.list(), "root": str(skills.root)}
                if bool(arguments.get("create_backup")):
                    data["backup"] = skills.backup(reason=str(arguments.get("reason") or "snapshot"))
                level = "read_only"
            elif action == "pin":
                data = {"skill": skills.pin(str(arguments.get("name") or ""), True)}
                level = "stateful"
            elif action == "unpin":
                data = {"skill": skills.pin(str(arguments.get("name") or ""), False)}
                level = "stateful"
            elif action == "set_enabled":
                data = {"skill": skills.set_enabled(str(arguments.get("name") or ""), bool(arguments.get("enabled", True)))}
                level = "stateful"
            elif action == "archive":
                data = {"skill": skills.archive(str(arguments.get("name") or ""), reason=arguments.get("reason"))}
                level = "filesystem_write"
            elif action == "restore":
                data = {"skill": skills.restore(str(arguments.get("name") or ""))}
                level = "filesystem_write"
            elif action == "rollback":
                data = {"rollback": skills.rollback(str(arguments.get("backup_id") or "").strip() or None)}
                level = "filesystem_write"
            elif action == "install_finance_templates":
                data = skills.install_finance_templates(overwrite=bool(arguments.get("overwrite")))
                level = "filesystem_write"
            else:
                raise ValueError(f"unsupported skill action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=str(arguments.get("name") or "skills"), idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    return {
        "agent_skill_list": skill_list,
        "agent_skill_view": skill_view,
        "agent_skill_save": skill_save,
        "agent_skill_manage": skill_manage,
    }

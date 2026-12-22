"""Compose the full-mode workspace, process and browser handlers."""

from __future__ import annotations

from pathlib import Path

from .capabilities.browser import build_browser_handlers
from .capabilities.handlers import ManagedHandlers
from .capabilities.terminal import build_terminal_handlers
from .capabilities.workspace import WorkspaceGuard, build_workspace_handlers
from .intents import ActionIntentStore
from .tools.policy import ToolPolicy


def build_general_tool_handlers(
    policy: ToolPolicy | None = None,
    *,
    state_path: Path | None = None,
    intent_store: ActionIntentStore | None = None,
) -> ManagedHandlers:
    guard = WorkspaceGuard(policy)
    intents = intent_store or ActionIntentStore()
    browser = build_browser_handlers(intents=intents)
    return ManagedHandlers({
        **build_workspace_handlers(guard=guard, state_path=state_path, intents=intents),
        **build_terminal_handlers(guard=guard, state_path=state_path, intents=intents),
        **browser,
    }, aclose=browser.aclose)

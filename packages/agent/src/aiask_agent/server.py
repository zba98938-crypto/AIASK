"""Stable HTTP and command-line entry points for the AIASK Agent."""

from .app.composition import create_app
from .fallback_server import build_server
from .runtime import AgentRuntime
from .server_cli import main
from .server_http_utils import json_dumps as _json_dumps
from .sessions import AgentSessionStore

__all__ = ["AgentRuntime", "AgentSessionStore", "build_server", "create_app", "main", "_json_dumps"]


if __name__ == "__main__":
    main()

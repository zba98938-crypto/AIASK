"""Export the current MCP registry as JSON on stdout."""
from __future__ import annotations

import json
from pathlib import Path
import sys


def main() -> None:
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root / "scripts"))
    from _integration_paths import inject_source_paths

    inject_source_paths(root)
    from akshare_mcp.tool_registry import build_tool_registry, summarize_tool_registry

    tools = build_tool_registry()
    print(json.dumps({"summary": summarize_tool_registry(tools), "tools": tools}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

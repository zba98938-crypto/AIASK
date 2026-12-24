#!/usr/bin/env python3
"""Compatibility entry point for ``python -m akshare_mcp.cli.audit_sync_factor_context_data``."""

if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from _cli_launcher import prepare_source

    prepare_source()

from akshare_mcp.cli.audit_sync_factor_context_data import main


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Compatibility entry point for ``python -m akshare_mcp.cli.free_data_daily_sync``."""

if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from _cli_launcher import prepare_source

    prepare_source()

from akshare_mcp.cli.free_data_daily_sync import main


if __name__ == "__main__":
    raise SystemExit(main())

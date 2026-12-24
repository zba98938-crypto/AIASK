#!/usr/bin/env python3
"""Compatibility entry point for ``python -m akshare_mcp.cli.run_factor_scheduler``."""

if __name__ == "__main__":
    if __package__:
        from ._runner_bootstrap import prepare_source
    else:
        from _runner_bootstrap import prepare_source
    prepare_source()

from akshare_mcp.cli.run_factor_scheduler import main


if __name__ == "__main__":
    raise SystemExit(main())

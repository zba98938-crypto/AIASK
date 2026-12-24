#!/usr/bin/env python3
"""Compatibility entry point for ``python -m strategy_factory.cli.run_factor_mining_factory``."""

if __name__ == "__main__":
    if __package__:
        from ._runner_bootstrap import prepare_source
    else:
        from _runner_bootstrap import prepare_source
    prepare_source()

from strategy_factory.cli.run_factor_mining_factory import main


if __name__ == "__main__":
    raise SystemExit(main())

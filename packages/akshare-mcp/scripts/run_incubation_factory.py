#!/usr/bin/env python3
"""Compatibility entry point for ``python -m strategy_factory.cli.run_incubation_factory``."""

if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from _cli_launcher import prepare_source
    prepare_source()

from strategy_factory.cli.run_incubation_factory import main


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Compatibility command for scripts/ops/factories/seal_strategy_holdout.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "../ops/factories/seal_strategy_holdout.py"), run_name="__main__")

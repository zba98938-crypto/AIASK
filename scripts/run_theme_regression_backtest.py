#!/usr/bin/env python3
"""Compatibility command for scripts/testing/scenarios/run_theme_regression_backtest.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "testing/scenarios/run_theme_regression_backtest.py"), run_name="__main__")

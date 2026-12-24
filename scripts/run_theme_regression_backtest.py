#!/usr/bin/env python3
"""Compatibility entry point. Implementation moved to scripts/testing/scenarios/run_theme_regression_backtest.py."""
from pathlib import Path
import runpy
globals().update(runpy.run_path(str(Path(__file__).resolve().parent / "testing" / "scenarios" / "run_theme_regression_backtest.py"), run_name=__name__))

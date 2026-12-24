#!/usr/bin/env python3
"""Compatibility command for scripts/testing/scenarios/strategy-incubation-history-replay.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "testing/scenarios/strategy-incubation-history-replay.py"), run_name="__main__")

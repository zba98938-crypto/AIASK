#!/usr/bin/env python3
"""Compatibility command for scripts/data/backfill/backfill_hitrate_stuck_outcomes.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "data/backfill/backfill_hitrate_stuck_outcomes.py"), run_name="__main__")

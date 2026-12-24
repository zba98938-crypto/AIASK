#!/usr/bin/env python3
"""Compatibility entry point. Implementation moved to scripts/data/backfill/backfill_hitrate_stuck_outcomes.py."""
from pathlib import Path
import runpy
globals().update(runpy.run_path(str(Path(__file__).resolve().parent / "data" / "backfill" / "backfill_hitrate_stuck_outcomes.py"), run_name=__name__))

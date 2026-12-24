#!/usr/bin/env python3
"""Compatibility entry point. Implementation moved to scripts/data/backfill/backfill_stock_profiles.py."""
from pathlib import Path
import runpy
globals().update(runpy.run_path(str(Path(__file__).resolve().parent / "data" / "backfill" / "backfill_stock_profiles.py"), run_name=__name__))

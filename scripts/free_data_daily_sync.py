#!/usr/bin/env python3
"""Compatibility command for scripts/data/sync/free_data_daily_sync.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "data/sync/free_data_daily_sync.py"), run_name="__main__")

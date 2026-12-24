#!/usr/bin/env python3
"""Compatibility command for scripts/data/sync/db_sync_tdx.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "data/sync/db_sync_tdx.py"), run_name="__main__")

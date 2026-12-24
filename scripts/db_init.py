#!/usr/bin/env python3
"""Compatibility command for scripts/ops/maintenance/db_init.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "ops/maintenance/db_init.py"), run_name="__main__")

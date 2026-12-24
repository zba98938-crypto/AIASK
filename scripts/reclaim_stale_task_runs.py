#!/usr/bin/env python3
"""Compatibility command for scripts/ops/maintenance/reclaim_stale_task_runs.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "ops/maintenance/reclaim_stale_task_runs.py"), run_name="__main__")

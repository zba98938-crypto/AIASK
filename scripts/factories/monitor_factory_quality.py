#!/usr/bin/env python3
"""Compatibility command for scripts/monitoring/monitor_factory_quality.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "../monitoring/monitor_factory_quality.py"), run_name="__main__")

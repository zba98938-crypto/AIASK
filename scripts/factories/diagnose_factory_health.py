#!/usr/bin/env python3
"""Compatibility command for scripts/monitoring/diagnose_factory_health.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "../monitoring/diagnose_factory_health.py"), run_name="__main__")

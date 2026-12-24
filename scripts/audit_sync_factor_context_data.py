#!/usr/bin/env python3
"""Compatibility command for scripts/data/sync/audit_sync_factor_context_data.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "data/sync/audit_sync_factor_context_data.py"), run_name="__main__")

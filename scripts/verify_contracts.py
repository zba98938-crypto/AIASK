#!/usr/bin/env python3
"""Compatibility command for scripts/diagnostics/verify_contracts.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "diagnostics/verify_contracts.py"), run_name="__main__")

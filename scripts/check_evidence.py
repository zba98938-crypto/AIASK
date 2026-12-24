#!/usr/bin/env python3
"""Compatibility command for scripts/diagnostics/check_evidence.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "diagnostics/check_evidence.py"), run_name="__main__")

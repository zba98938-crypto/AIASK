#!/usr/bin/env python3
"""Compatibility command for scripts/testing/strategy-execution-audit-acceptance.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "testing/strategy-execution-audit-acceptance.py"), run_name="__main__")

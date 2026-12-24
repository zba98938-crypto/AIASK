#!/usr/bin/env python3
"""Compatibility command for scripts/dependencies/aiask_venv_bootstrap.py."""
from pathlib import Path
import runpy

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "dependencies/aiask_venv_bootstrap.py"), run_name="__main__")

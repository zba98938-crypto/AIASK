#!/usr/bin/env python3
"""Compatibility entry point for the diagnostic command moved to scripts/diagnostics."""
from pathlib import Path
import runpy

TARGET = Path(__file__).resolve().parent / "diagnostics" / "verify_contracts.py"
globals().update(runpy.run_path(str(TARGET), run_name=__name__))

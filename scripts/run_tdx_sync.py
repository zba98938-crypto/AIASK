#!/usr/bin/env python3
"""Compatibility entry point. Implementation moved to scripts/data/sync/run_tdx_sync.py."""
from pathlib import Path
import runpy
globals().update(runpy.run_path(str(Path(__file__).resolve().parent / "data" / "sync" / "run_tdx_sync.py"), run_name=__name__))

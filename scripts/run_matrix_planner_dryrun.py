#!/usr/bin/env python3
"""Compatibility entry point. Implementation moved to scripts/testing/scenarios/run_matrix_planner_dryrun.py."""
from pathlib import Path
import runpy
globals().update(runpy.run_path(str(Path(__file__).resolve().parent / "testing" / "scenarios" / "run_matrix_planner_dryrun.py"), run_name=__name__))

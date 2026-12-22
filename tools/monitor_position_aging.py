"""Compatibility command for scripts/diagnostics/monitor_position_aging.py."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    directory = Path(__file__).resolve().parents[1] / "scripts" / "diagnostics"
    sys.path.insert(0, str(directory))
    runpy.run_path(str(directory / "monitor_position_aging.py"), run_name="__main__")

"""Source checkout setup for the backwards-compatible factory scripts."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _cli_launcher import prepare_source

__all__ = ["prepare_source"]

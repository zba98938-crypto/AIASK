#!/usr/bin/env python3
"""Count recorded submission lanes without changing the database."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import show_lanes

if __name__ == "__main__":
    with open_readonly() as db:
        show_lanes(db)

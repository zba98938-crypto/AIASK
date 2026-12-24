#!/usr/bin/env python3
"""Quick check of recorded strategy lanes."""

from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import show_lanes

if __name__ == "__main__":
    with open_readonly() as db:
        show_lanes(db)

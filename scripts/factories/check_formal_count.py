#!/usr/bin/env python3
"""Count recorded submission lanes without changing the database."""

from _paths import DB_PATH, open_readonly
from diagnostics._strategy_snapshot import show_lanes

if __name__ == "__main__":
    with open_readonly(DB_PATH) as db:
        show_lanes(db)

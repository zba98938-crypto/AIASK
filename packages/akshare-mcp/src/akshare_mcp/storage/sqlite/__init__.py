"""Compatibility shell for the canonical shared SQLite storage package."""

from __future__ import annotations

import sys

from aiask_quant_core.storage.sqlite import (
    MarketReadRepository,
    PaperLedgerRepository,
    SQLiteAdapter,
    StorageContext,
    VectorRepository,
    app_core_migrations,
    await_with_db_cleanup,
    close_db,
    drain_cleanup_callbacks,
    get_db,
    run_with_db_cleanup,
    schema_base,
    vector_unified,
)

# Both names remain in use by tools/scripts. Avoid importing the entire
# implementation tree or exposing its internal modules through the host.
sys.modules[__name__ + ".app_core_migrations"] = app_core_migrations
sys.modules[__name__ + ".schema_base"] = schema_base
sys.modules[__name__ + ".vector_unified"] = vector_unified

__all__ = [
    "SQLiteAdapter",
    "MarketReadRepository",
    "PaperLedgerRepository",
    "VectorRepository",
    "StorageContext",
    "get_db",
    "close_db",
    "drain_cleanup_callbacks",
    "await_with_db_cleanup",
    "run_with_db_cleanup",
]

"""Factory schema bootstrap. All steps share the caller's connection and transaction.

The order is part of the upgrade contract: preserve statement batches, column
backfills and view creation even when several domains share a batch. The
registered owner and migration key remain in factory_schema.
"""
from __future__ import annotations

import logging

from .schema.catalog import init_catalog
from .schema.evidence import init_evidence
from .schema.incubation import init_incubation
from .schema.lineage import init_lineage
from .schema.runs import init_runs
from .schema.signals import init_signals
from .schema.themes import init_themes
from .schema.vectors import init_vectors

logger = logging.getLogger(__name__)


async def init_strategy_tables(conn, sqlite_python_enabled: bool = False) -> None:
    """Create / migrate all strategy-related tables.

    Args:
        conn: an async SQLite-compatible connection.
        sqlite_python_enabled: whether database-side vector search is enabled.
    """

    await init_catalog(conn)
    await init_signals(conn)
    await init_lineage(conn)
    await init_evidence(conn)
    await init_runs(conn)
    await init_themes(conn)
    await init_incubation(conn)
    await init_vectors(conn, sqlite_python_enabled)
    logger.info("Strategy tables initialized (sqlite_python=%s)", sqlite_python_enabled)

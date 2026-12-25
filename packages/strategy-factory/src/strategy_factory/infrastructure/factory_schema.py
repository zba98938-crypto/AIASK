"""Factory-domain schema ownership.

Phase 2 of the extraction plan. Strategy Factory declares which tables it owns
and registers itself as their schema initializer, so ``quant-core`` no longer
hardcodes the lookup.

Ownership is now both nominal and physical:

* :mod:`strategy_factory.infrastructure.factory_schema_ddl` runs the ordered
  steps in the sibling schema package on the caller's connection;
* quant-core resolves the registered provider for existing callers of
  ``schema_strategy`` without importing this package;
* this module is the registered initializer of record, so the migration ledger
  attributes the tables to Strategy Factory.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


#: Schema namespace this package owns.
FACTORY_SCHEMA_NAMESPACE = "strategy_runtime"

#: Migration key for the factory-domain bootstrap.
FACTORY_SCHEMA_MIGRATION_KEY = "sqlite_bootstrap_v1"

#: Module recorded as the owner in the migration ledger.
FACTORY_SCHEMA_SOURCE = "strategy_factory.infrastructure.factory_schema"


def _owned_initializer() -> Any:
    """The DDL body, now physically owned by this package."""
    from .factory_schema_ddl import init_strategy_tables

    return init_strategy_tables


async def init_factory_schema(conn: Any, sqlite_python_enabled: bool = False) -> None:
    """Create or migrate every factory-domain table. Idempotent."""
    initializer = _owned_initializer()
    await initializer(conn, sqlite_python_enabled)


def register_factory_schema() -> dict[str, Any]:
    """Register Strategy Factory as the owner of the factory-domain schema.

    Idempotent. Returns what was registered so a caller can report provenance
    instead of assuming it succeeded.
    """
    try:
        from aiask_quant_core.storage.sqlite.schema_providers import (
            register_schema_initializer,
            schema_source,
        )
    except ModuleNotFoundError as exc:
        logger.debug("factory schema registration skipped: %s", exc)
        return {"registered": False, "reason": f"schema_registry_unavailable:{exc}"}

    register_schema_initializer(
        FACTORY_SCHEMA_NAMESPACE,
        init_factory_schema,
        source_module=FACTORY_SCHEMA_SOURCE,
    )
    from .factory_repository import register_factory_repository

    register_factory_repository()
    return {
        "registered": True,
        "namespace": FACTORY_SCHEMA_NAMESPACE,
        "source_module": schema_source(FACTORY_SCHEMA_NAMESPACE),
    }


def factory_domain_tables() -> tuple[str, ...]:
    """The factory-domain table inventory, sorted.

    Derived from the structural fingerprint module so there is one inventory, not
    two that can drift.
    """
    try:
        from aiask_quant_core.storage.sqlite.factory_schema_fingerprint import (
            FACTORY_TABLE_NAMES,
            FACTORY_TABLE_PREFIXES,
            VECTOR_PLATFORM_TABLES,
        )
    except ModuleNotFoundError:  # pragma: no cover - standalone without quant-core
        return ()
    del FACTORY_TABLE_PREFIXES, VECTOR_PLATFORM_TABLES
    return tuple(sorted(FACTORY_TABLE_NAMES))


def audit_full_schema(database: Path | str) -> dict[str, Any]:
    """Strict read-only acceptance: all owners, shipped object definitions and migration ledger."""
    from aiask_quant_core.storage.sqlite.schema_audit import audit_database

    try:
        expected = json.loads(Path(__file__).with_name("factory.v1.json").read_bytes())
        if not isinstance(expected, dict) or not expected:
            raise ValueError("invalid factory manifest")
    except (OSError, ValueError) as exc:
        return {"ok": False, "blocking_reasons": ["factory_manifest_unavailable"], "detail": str(exc)}
    return audit_database(database, factory=expected)


async def verify_factory_schema(conn: Any) -> dict[str, Any]:
    """Basic named-table probe and column fingerprint for an open connection.

    The historical 'complete' field only covers this probe. It cannot establish
    index, object definition or migration integrity. Use audit_full_schema for that.
    """
    try:
        from aiask_quant_core.storage.sqlite.factory_schema_fingerprint import (
            collect_factory_schema,
            fingerprint_schema,
            missing_expected_tables,
        )
    except ModuleNotFoundError as exc:
        return {"verified": False, "reason": f"fingerprint_unavailable:{exc}"}

    schema = await collect_factory_schema(conn)
    missing = missing_expected_tables(schema)
    return {
        "verified": True,
        "scope": "basic_factory_tables",
        "full_audit_performed": False,
        "namespace": FACTORY_SCHEMA_NAMESPACE,
        "table_count": len(schema),
        "missing_tables": missing,
        "complete": not missing,
        "fingerprint": fingerprint_schema(schema),
    }


__all__ = [
    "FACTORY_SCHEMA_MIGRATION_KEY",
    "FACTORY_SCHEMA_NAMESPACE",
    "FACTORY_SCHEMA_SOURCE",
    "audit_full_schema",
    "factory_domain_tables",
    "init_factory_schema",
    "register_factory_schema",
    "verify_factory_schema",
]

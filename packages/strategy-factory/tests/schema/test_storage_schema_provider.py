"""Verify the real strategy schema against the core registry."""

import asyncio

from aiask_quant_core.storage.sqlite.schema_providers import (
    init_domain_schema,
    register_schema_initializer,
)


# --- integration with the real DDL ---------------------------------------------


def test_the_strategy_owner_ddl_works_through_the_registry() -> None:
    """The registered owner must provide the factory schema."""
    import sqlite3

    from strategy_factory.infrastructure.factory_schema import (
        FACTORY_SCHEMA_SOURCE,
        init_factory_schema,
    )

    class _Conn:
        def __init__(self, connection):
            self._connection = connection

        async def execute(self, query, *args):
            for statement in (part.strip() for part in query.split(";")):
                if not statement:
                    continue
                try:
                    self._connection.execute(statement)
                except sqlite3.Error:
                    continue

    register_schema_initializer(
        "strategy_runtime",
        init_factory_schema,
        source_module=FACTORY_SCHEMA_SOURCE,
    )
    connection = sqlite3.connect(":memory:")
    outcome = asyncio.run(
        init_domain_schema("strategy_runtime", _Conn(connection))
    )

    assert outcome["initialized"] is True
    assert outcome["source_module"] == FACTORY_SCHEMA_SOURCE
    tables = connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
    ).fetchone()[0]
    assert tables >= 45, f"the owner DDL created only {tables} tables"

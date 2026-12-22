from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from .schema_audit import LEDGER_SQL, OBJECTS_SQL, file_errors, load_manifest, object_digests

logger = logging.getLogger(__name__)

_SCHEMA_MIGRATION_TABLE = "mcp_schema_migrations"
_APP_CORE_NAMESPACE = "app_core"
_APP_CORE_SOURCE_MODULE = "aiask_quant_core.storage.sqlite.app_core_migrations"
_APP_CORE_MIGRATIONS_DIR = Path(__file__).resolve().parent / "app_core_migrations"


class SchemaMigrationDrift(RuntimeError):
    """An applied version no longer matches its immutable SQL source."""

    def __init__(self, migration_key: str, recorded: str, expected: str):
        self.migration_key = migration_key
        self.recorded_checksum = recorded
        self.expected_checksum = expected
        super().__init__(
            f"app_core migration {migration_key} has changed after application; "
            "restore the original SQL and add a new version instead of rewriting the ledger"
        )


async def ensure_schema_migration_table(conn) -> None:
    await conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_SCHEMA_MIGRATION_TABLE} (
            id INTEGER PRIMARY KEY,
            namespace TEXT NOT NULL,
            migration_key TEXT NOT NULL,
            checksum TEXT NOT NULL,
            source_module TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(namespace, migration_key)
        );
        CREATE INDEX IF NOT EXISTS idx_mcp_schema_migrations_namespace_applied
            ON {_SCHEMA_MIGRATION_TABLE}(namespace, applied_at DESC);
        """
    )


async def record_schema_namespace_checkpoint(
    conn,
    *,
    namespace: str,
    migration_key: str,
    source_module: str,
) -> None:
    if namespace == _APP_CORE_NAMESPACE:
        raise ValueError("app_core is reserved for immutable SQL versions")
    await ensure_schema_migration_table(conn)
    checksum = hashlib.sha256(f"{namespace}:{migration_key}:{source_module}".encode("utf-8")).hexdigest()
    existing = await conn.fetchrow(
        f"""
        SELECT checksum
          FROM {_SCHEMA_MIGRATION_TABLE}
         WHERE namespace = $1
           AND migration_key = $2
         LIMIT 1
        """,
        namespace,
        migration_key,
    )
    if existing and str(existing["checksum"]) == checksum:
        return
    if existing and str(existing["checksum"]) != checksum:
        # A provenance record may change owners. It is never SQL evidence.
        logger.info(
            "Refreshing schema namespace checkpoint checksum: %s/%s",
            namespace,
            migration_key,
        )
        await conn.execute(
            f"""
            UPDATE {_SCHEMA_MIGRATION_TABLE}
               SET checksum = $3,
                   source_module = $4
             WHERE namespace = $1
               AND migration_key = $2
            """,
            namespace,
            migration_key,
            checksum,
            source_module,
        )
        return
    await conn.execute(
        f"""
        INSERT INTO {_SCHEMA_MIGRATION_TABLE} (namespace, migration_key, checksum, source_module)
        VALUES ($1, $2, $3, $4)
        """,
        namespace,
        migration_key,
        checksum,
        source_module,
    )


def migration_scripts() -> dict[str, str]:
    return {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted(_APP_CORE_MIGRATIONS_DIR.glob("*.sql"))
    }


async def _verify_objects(conn, expected: dict[str, str]) -> None:
    actual = object_digests(await conn.fetch(OBJECTS_SQL), expected)
    for key, digest in expected.items():
        if actual.get(key) != digest:
            raise SchemaMigrationDrift(key, actual.get(key, "missing"), digest)


async def run_app_core_migrations(conn) -> None:
    scripts = migration_scripts()
    manifest = load_manifest("app_core")
    errors = file_errors(scripts, manifest)
    if errors or not manifest:
        raise SchemaMigrationDrift(errors[0] if errors else "empty_manifest", "source", "reviewed_manifest")
    objects = await conn.fetch(OBJECTS_SQL)
    # SQLite identifiers ignore ASCII case and views share table names.
    # Use the permissive comparison only for presence; identity is exact.
    lower = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    present = {
        row["name"].translate(lower)
        for row in objects
        if row["type"] in {"table", "view", "index"}
    }
    if _SCHEMA_MIGRATION_TABLE in present:
        # Even CREATE INDEX IF NOT EXISTS could mutate a damaged ledger.
        # Verify before *any* DDL or attempted upgrade.
        await _verify_objects(conn, load_manifest("ledger"))
        rows = await conn.fetch(LEDGER_SQL)
    else:
        rows = []
    if not rows:
        owned = {name for version in manifest.values() for name in version["objects"]}
        orphaned = sorted(key for key in owned if key.partition(":")[2].translate(lower) in present)
        if orphaned:
            raise SchemaMigrationDrift(orphaned[0], "no_ledger", "versioned_object")
        await ensure_schema_migration_table(conn)
    keys = sorted(manifest)
    expected = {}
    # Reject a gap, a new unsupported version, or any mismatch before running
    # pending SQL. A historically refreshed checksum alone proves nothing.
    for index, row in enumerate(rows):
        key = row["migration_key"]
        if not isinstance(key, str):
            raise SchemaMigrationDrift("invalid_migration_key", "non_text", "text")
        if index >= len(keys) or key != keys[index]:
            raise SchemaMigrationDrift(key, "unexpected_version", "ordered_prefix")
        checksum = manifest[key]["sha256"]
        if row["checksum"] != checksum:
            raise SchemaMigrationDrift(key, str(row["checksum"]), checksum)
        expected.update(manifest[key]["objects"])
    if expected:
        await _verify_objects(conn, expected)

    for key in keys[len(rows):]:
        version = manifest[key]
        logger.info("Applying app_core migration: %s", key)
        async with conn.transaction():
            await conn.execute_migration(scripts[key])
            await _verify_objects(conn, version["objects"])
            await conn.execute(
                f"""
                INSERT INTO {_SCHEMA_MIGRATION_TABLE} (namespace, migration_key, checksum, source_module)
                VALUES ($1, $2, $3, $4)
                """,
                _APP_CORE_NAMESPACE, key, version["sha256"], _APP_CORE_SOURCE_MODULE,
            )

"""Exercise the registered factory schema on a disposable SQLite database."""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _integration_paths import inject_source_paths, runtime_temp_dir

EXPECTED_TABLES = [
    "strategy_factory_theme_nodes",
    "strategy_factory_theme_edges",
    "strategy_factory_event_injections",
    "strategy_factory_event_task_lineage",
    "strategy_factory_theme_exposure",
]


async def main() -> int:
    inject_source_paths(Path(__file__).resolve().parents[3])
    from aiask_quant_core.storage import SQLiteAdapter
    from strategy_factory.api.runtime import audit_full_schema, register_factory_schema

    if not register_factory_schema()["registered"]:
        print("[probe] FAIL: factory schema provider unavailable")
        return 1
    with tempfile.TemporaryDirectory(prefix="aiask_probe_", dir=runtime_temp_dir()) as tmp:
        path = Path(tmp) / "probe.sqlite3"
        adapter = SQLiteAdapter(path=path)
        try:
            await adapter.initialize()
            rows = await adapter.fetch("SELECT name FROM sqlite_master WHERE type='table'")
        except Exception as exc:
            print(f"[probe] FAIL: adapter initialization or query failed: {exc}")
            return 1
        finally:
            await adapter.close()
        audit = audit_full_schema(path)
        if not audit["ok"]:
            print("[probe] FAIL: strict schema audit:", audit["blocking_reasons"])
            return 2

    names = {row["name"] for row in rows}
    print(f"[probe] total tables created: {len(names)}")
    for table in EXPECTED_TABLES:
        print(f"  {'OK' if table in names else 'MISSING':<8} {table}")
    if not names.issuperset(EXPECTED_TABLES):
        print("[probe] FAIL: at least one expected table missing")
        return 2
    if "strategy_factory_company_mainbz" in names:
        print("[probe] WARN: forbidden strategy_factory_company_mainbz exists")
    print("[probe] PASS: all 5 event-driven tables present after real adapter init; strict schema audit passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

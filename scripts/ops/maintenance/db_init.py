#!/usr/bin/env python3
"""统一数据库初始化脚本。

创建主库、工厂表、任务板和初始化所需的系统记录。
数据库路径：AIASK_SQLITE_PATH / AKSHARE_MCP_SQLITE_PATH，默认在 AIASK_RUNTIME_HOME/data/db/akshare_mcp.sqlite3

用法：
    python scripts/ops/maintenance/db_init.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _integration_paths import default_sqlite_path, default_task_board_path, inject_source_paths  # noqa: E402


async def main() -> None:
    inject_source_paths(Path(__file__).resolve().parents[3])
    from aiask_quant_core.storage import SQLiteAdapter
    from strategy_factory.api.maintenance import FactoryTaskBoard
    from strategy_factory.api.runtime import audit_full_schema, register_factory_schema

    if not register_factory_schema()["registered"]:
        raise RuntimeError("factory schema provider unavailable")
    path = default_sqlite_path()
    db = SQLiteAdapter(path)
    try:
        await db.initialize()
        table_count = await db.fetchval("SELECT COUNT(*) FROM sqlite_master WHERE type='table'")
        await db.fetchval("SELECT 1 FROM strategy_task_runs LIMIT 1")
    finally:
        await db.close()

    audit = audit_full_schema(path)
    if not audit["ok"]:
        raise RuntimeError(f"schema audit failed: {audit['blocking_reasons']}")
    board = FactoryTaskBoard(default_task_board_path())
    board.initialize()
    print(f"主数据库初始化完成 {path}，共 {table_count} 张表，{path.stat().st_size / 1048576:.1f} MB")
    print(f"TaskBoard 初始化完成 {board.path}")


if __name__ == "__main__":
    asyncio.run(main())

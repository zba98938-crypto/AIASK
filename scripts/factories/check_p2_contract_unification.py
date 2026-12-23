#!/usr/bin/env python3
"""在项目内一次性样例库上核对公开契约和兼容导出。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from _integration_paths import inject_source_paths  # noqa: E402

inject_source_paths(ROOT)


@asynccontextmanager
async def sample_store():
    """Use the real schema and adapter without selecting the configured market database."""
    from aiask_quant_core.runtime_paths import runtime_temp_dir
    from aiask_quant_core.storage import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema

    if not register_factory_schema()["registered"]:
        raise RuntimeError("factory schema provider unavailable")
    with TemporaryDirectory(prefix="contract-", dir=runtime_temp_dir()) as stage:
        db = SQLiteAdapter(Path(stage) / "sample.sqlite3")
        try:
            await db.initialize()
            for key, status, stage_name, state in (
                ("active", "incubating", "warmup", "active"),
                ("paper", "submitted", "warmup", "active"),
                ("diagnostic", "submitted", "diagnostic", "active"),
                ("listed", "listed", "regular", "active"),
                ("retired", "submitted", "warmup", "inactive"),
            ):
                await db.execute(
                    "INSERT INTO strategies(id,name,strategy_type,status) VALUES (?,?,?,?)",
                    key, key, "momentum", status,
                )
                await db.execute(
                    "INSERT INTO strategy_incubation_accounts(strategy_id,account_id,stage,status) VALUES (?,?,?,?)",
                    key, f"account-{key}", stage_name, state,
                )
            yield db
        finally:
            await db.close()


async def check_contract() -> bool:
    from akshare_mcp.services.strategy_lifecycle_shared import execution_universe_contract as compat
    from strategy_factory.api import contracts

    for name in ("ExecutionUniverseContract", "ExecutionUniverseQuery", "ExecutionUniverseStrategy", "ExecutableStrategy"):
        if getattr(contracts, name) is not getattr(compat, name):
            print(f"[FAIL] {name} 的兼容导出与公开契约不一致")
            return False

    contract = contracts.ExecutionUniverseContract()
    async with sample_store() as db:
        for options, expected in (
            ({}, {"active", "paper"}),
            ({"include_paper": False}, {"active"}),
            ({"include_listed": True, "include_diagnostic": True}, {"active", "paper", "listed", "diagnostic"}),
        ):
            rows = await contract.list_executable_strategies(db, contracts.ExecutionUniverseQuery(**options))
            observed = {row.strategy_id: row.account_id for row in rows}
            if len(rows) != len(expected) or observed != {key: f"account-{key}" for key in expected}:
                print(f"[FAIL] 样例策略或账户绑定不匹配 {options} {observed}")
                return False
    print("[PASS] P2 公开契约、兼容导出、范围过滤及账户绑定一致")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(check_contract()) else 1)

#!/usr/bin/env python3
"""在一个只读快照内比较信号跟踪和孵化入口实际选取的策略。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from _integration_paths import inject_source_paths  # noqa: E402

inject_source_paths(ROOT)


async def tracking_snapshot(db):
    from akshare_mcp.services.signal_tracker import SignalTracker

    # The two services normally page and order candidates differently. Give
    # each loader space for the whole snapshot, including repeated bindings.
    count = await db.fetchval("SELECT COUNT(*) FROM strategies")
    bindings = await db.fetch("SELECT strategy_id,account_id FROM strategy_incubation_accounts WHERE status='active'")
    limit = count + len(bindings) + 1
    tracker = await SignalTracker._load_executable_strategies_with_fallback(db, limit=limit)
    tracked = {r["id"]: r["account_id"] for r in tracker}
    active = {(r["strategy_id"], r["account_id"]) for r in bindings}
    return tracked, active, limit


async def compare(db) -> bool:
    from akshare_mcp.services.incubation_factory.cohorts import IncubationCohortService

    tracked, active, limit = await tracking_snapshot(db)
    cohorts = IncubationCohortService(dry_run=True, auto_apply_review=False)
    incubating = await cohorts.incubating(db, limit=limit)
    paper = await cohorts.paper(db, limit=limit)

    selected = {r["id"] for r in incubating + paper}
    unbound = {key for key, value in tracked.items() if (key, value) not in active}
    mismatched = {r["id"] for r in paper if tracked.get(r["id"]) != r.get("paper_account_id")}
    print(f"信号跟踪 {len(tracked)} 个，孵化与观察 {len(selected)} 个，已排除分页影响。")
    if not tracked and not selected:
        print("[WARN] 没有可供比较的策略，无法确认一致性。")
        return False
    problems = {
        "仅信号跟踪": tracked.keys() - selected,
        "仅孵化与观察": selected - tracked.keys(),
        "账户不匹配": mismatched | unbound,
    }
    for label, ids in problems.items():
        if ids:
            print(f"[WARN] {label} {len(ids)} 个，示例 {sorted(ids)[:5]}")
    if any(problems.values()):
        print("请核对账户状态、观察阶段和进入观察池的开关。")
        return False
    print("[OK] 此快照内两个入口的策略范围一致，模拟账户绑定有效。")
    return True


@asynccontextmanager
async def open_snapshot():
    """Pin all queries to one read-only SQLite transaction."""
    from aiask_quant_core.runtime_paths import resolve_sqlite_path
    from aiask_quant_core.storage import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema

    path = resolve_sqlite_path()
    if not path.is_file():
        raise SystemExit(f"database not found: {path}")
    if not register_factory_schema()["registered"]:
        raise RuntimeError("factory schema provider unavailable")
    db = SQLiteAdapter(path, read_only=True)
    try:
        await db.initialize()
        async with db.acquire() as conn, conn.transaction():
            yield db
    finally:
        await db.close()


async def main() -> bool:
    async with open_snapshot() as db:
        return await compare(db)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)

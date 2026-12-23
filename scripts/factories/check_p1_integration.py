#!/usr/bin/env python3
"""通过本地样例核对 SignalTracker 与生命周期诊断，避免访问运行库。"""

from __future__ import annotations

import asyncio

if __package__:
    from .check_p2_contract_unification import sample_store
    from .diagnose_factory_health import FactoryHealthDiagnostics
else:
    from check_p2_contract_unification import sample_store
    from diagnose_factory_health import FactoryHealthDiagnostics


async def check_integration() -> bool:
    from akshare_mcp.services.signal_tracker import SignalTracker

    async with sample_store() as db:
        rows = await SignalTracker._load_executable_strategies_with_fallback(db)
        expected = {"active": "account-active", "paper": "account-paper"}
        if len(rows) != len(expected) or {r["id"]: r["account_id"] for r in rows} != expected:
            print("[FAIL] SignalTracker 返回的策略范围或模拟账户绑定不一致")
            return False
        print("[PASS] SignalTracker 只返回样例中默认可执行的两个策略")
        diagnostic = FactoryHealthDiagnostics(db_path=str(db.path))
        if not diagnostic._connect_db():
            return False
        try:
            diagnostic.check_strategy_lifecycle_state()
            details = diagnostic.results["checks"][-1]["details"]
            if not details.get("ledger_enabled") or details.get("physical_stats") != {
                "submitted": 3, "listed": 1, "incubating": 1,
            }:
                print("[FAIL] 生命周期台账统计不符合样例")
                return False
            print("[PASS] 生命周期诊断已按台账统计五条样例")
        finally:
            diagnostic.conn.close()
    return True


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(check_integration()) else 1)

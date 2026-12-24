#!/usr/bin/env python3
"""
四工厂启动前置条件检查

只核对静态结构、文件和数据概况。
"""

import sys

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _integration_paths import default_sqlite_path, runtime_path
from diagnostics._readonly import open_readonly

from diagnostics._strategy_snapshot import show_lanes

SCRIPTS_DIR = Path(__file__).resolve().parents[2]


def check_database():
    """检查数据库状态"""
    print("\n[1] 数据库检查")
    print("-" * 80)

    if not default_sqlite_path().exists():
        print("  ❌ 数据库不存在")
        return False

    with open_readonly() as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(strategies)")}
        if not {"status", "id"} <= cols or not cols.intersection({"params", "incubating"}):
            print("  无法读取策略状态与通道字段")
            return False
        show_lanes(db)
    return True


def check_quality_session():
    """检查是否有 Quality Session 正在运行"""
    print("\n[2] Quality Session 检查")
    print("-" * 80)

    sessions_dir = runtime_path("logs", "strategy_factory_quality_sessions")
    if not sessions_dir.exists():
        print("  ⚠️  没有 Quality Session 历史")
        return True  # 不是必须的

    # 查找最新的会话
    sessions = sorted(
        sessions_dir.glob("strategy_factory_quality_*"), key=lambda p: p.stat().st_mtime, reverse=True
    )

    if sessions:
        latest = sessions[0]
        print(f"  ℹ️  最新 Quality Session: {latest.name}")

        lock_file = latest / "session.lock.json"
        if lock_file.exists():
            print("  ℹ️  Quality Session 可能正在运行")
            print("     建议: 让 Quality Session 运行完成或停止后再启动四工厂")
            return True

    print("  ✅ 最新会话未发现锁文件")
    return True


def check_scripts():
    """检查必需的脚本文件"""
    print("\n[3] 脚本文件检查")
    print("-" * 80)

    required = [
        "scripts/factories/run_strategy_factory.py",
        "scripts/factories/run_factor_mining_factory.py",
        "scripts/factories/run_incubation_factory.py",
        "scripts/factories/run_market_event_ingest.py",
        "scripts/factories/run_three_factories.py",
        "scripts/factories/run_all_factories.py",
        "scripts/factories/run_signal_tracker.py",
    ]

    all_exist = True
    for script in required:
        path = SCRIPTS_DIR.parent / script
        if path.is_file():
            print(f"  ✅ {script}")
        else:
            print(f"  ❌ {script} 不存在")
            all_exist = False

    return all_exist


def check_environment():
    """检查环境变量"""
    print("\n[4] 环境变量检查")
    print("-" * 80)

    import os

    # 检查语义契约
    semantic_contracts = [
        "STRATEGY_FACTORY_EVIDENCE_CONTRACT_ENABLED",
        "STRATEGY_FACTORY_PREDICTION_CONTRACT_ENABLED",
        "STRATEGY_FACTORY_CONFIDENCE_CONTRACT_ENABLED",
    ]

    for key in semantic_contracts:
        value = os.environ.get(key)
        if value == "1":
            print(f"  ✅ {key}=1")
        else:
            print(f"  ⚠️  {key} 未设置（建议设置为 1）")

    # 检查 API key（如果需要）
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if api_key:
        print("  ✅ ANTHROPIC_API_KEY 已设置")
    else:
        print("  ⚠️  ANTHROPIC_API_KEY 未设置（如果使用 LLM 生成因子，需要设置）")

    return True


def check_data_freshness():
    """检查数据新鲜度"""
    print("\n[5] 数据新鲜度检查")
    print("-" * 80)

    if not default_sqlite_path().is_file():
        print("  数据库不存在，无法检查数据新鲜度")
        return False
    with open_readonly() as db:
        latest = db.execute("SELECT MAX(signal_date) FROM strategy_signals").fetchone()[0]
        measured = db.execute("SELECT COUNT(actual_return) FROM signal_forward_returns").fetchone()[0]
        print(f"  最新信号日期: {latest}" if latest else "  没有信号数据")
        print(f"  前向收益非空记录: {measured}")
    return True


def main():
    print("=" * 80)
    print("四工厂启动前置条件检查")
    print("=" * 80)

    checks = [
        ("数据库", check_database),
        ("Quality Session", check_quality_session),
        ("脚本文件", check_scripts),
        ("环境变量", check_environment),
        ("数据新鲜度", check_data_freshness),
    ]

    all_passed = True
    for name, check_func in checks:
        try:
            passed = check_func()
            if not passed:
                all_passed = False
        except Exception as e:
            print(f"\n  ❌ {name} 检查失败: {e}")
            all_passed = False

    # 总结
    print("\n" + "=" * 80)
    print("检查结果总结")
    print("=" * 80)

    if all_passed:
        print("静态检查完成。数据是否足够、会话锁是否有效和运行条件仍需单独核实。")
        return 0
    print("部分静态检查失败，请核对上面的检查结果。")
    return 1


if __name__ == "__main__":
    sys.exit(main())

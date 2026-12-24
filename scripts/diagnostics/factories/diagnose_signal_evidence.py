#!/usr/bin/env python3
"""Distinguish missing signals from missing evidence in the observe lane."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import strategy_rows


def main():
    with open_readonly() as db:
        observe = {
            row[0]
            for row in db.execute(f"SELECT id FROM ({strategy_rows(db)}) WHERE recorded_lane='observe_incubation'")
        }
        traded, signalled, evidence = (
            observe.intersection(row[0] for row in db.execute(f"SELECT DISTINCT strategy_id FROM {table}"))
            for table in ("paper_trades", "strategy_signals", "strategy_signal_evidence")
        )
        missing = traded - signalled
        print(f"observe_incubation 策略数: {len(observe)}")
        print(f"有 paper_trades 的策略: {len(traded)}")
        print(f"有 strategy_signals 的策略: {len(signalled)}")
        print(f"有 strategy_signal_evidence 的策略: {len(evidence)}")
        print(f"Signal Evidence Gap: {len(missing)} (有交易但无信号记录)")
        for sid in sorted(missing)[:5]:
            print(f"  {sid}")
        print(f"有交易但无 signal evidence 的策略: {len(traded - evidence)}")


if __name__ == "__main__":
    main()

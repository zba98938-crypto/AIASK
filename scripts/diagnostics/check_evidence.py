"""Count and sample signal evidence, including rows with no strategy link."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnostics._readonly import open_readonly


def main():
    with open_readonly() as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_signal_evidence'"
        ).fetchone()
        print(f"strategy_signal_evidence exists: {bool(exists)}")
        if not exists:
            return
        total, signals = db.execute(
            "SELECT COUNT(*), COUNT(DISTINCT signal_id) FROM strategy_signal_evidence"
        ).fetchone()
        print(f"Total evidence records: {total:,}")
        print(f"Unique signal_ids: {signals:,}")
        print("Sample (first 3):")
        for signal, strategy in db.execute("SELECT signal_id, strategy_id FROM strategy_signal_evidence LIMIT 3"):
            print(f"  signal: {str(signal)[:30]} strategy: {str(strategy)[:30]}")


if __name__ == "__main__":
    main()

"""Report contract field coverage for the observe lane."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import show_contract_coverage

if __name__ == "__main__":
    print("契约字段覆盖率（只统计非空字段，门禁结果以执行审计为准）")
    with open_readonly() as db:
        show_contract_coverage(db)

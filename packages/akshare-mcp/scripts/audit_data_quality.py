#!/usr/bin/env python3
"""Write an inventory of the selected SQLite database without initializing it."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "aiask-quant-core/src"))
from aiask_quant_core.maintenance import atomic_text_output, open_readonly, quote_identifier, report_path, table_names
from aiask_quant_core.runtime_paths import project_database_path, resolve_sqlite_path, runtime_path


def audit(source: Path) -> dict:
    report = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "database": str(source), "tables": {}, "issues": [],
    }
    with open_readonly(source) as conn:
        conn.execute("BEGIN")
        for table in table_names(conn):
            quoted = quote_identifier(table)
            count = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            columns = {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}
            stats = {"count": count, "columns": len(columns)}
            for candidate in ("updated_at", "time", "trade_date", "created_at"):
                if candidate in columns:
                    row = conn.execute(f"SELECT MIN({candidate}), MAX({candidate}) FROM {quoted}").fetchone()
                    stats[f"{candidate}_min"], stats[f"{candidate}_max"] = row
                    break
            if count == 0:
                report["issues"].append({"level": "warning", "message": f"{table} is empty"})
            report["tables"][table] = stats
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite-path", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    source = project_database_path(args.sqlite_path) if args.sqlite_path else resolve_sqlite_path()
    output = report_path(args.output or runtime_path("reports", "data_quality_report.json"), source=source)
    report = audit(source)
    with atomic_text_output(output, source=source) as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2, default=str)
    print(f"Audited {len(report['tables'])} tables from {source}")
    print(f"Report written to {output}")


if __name__ == "__main__":
    main()

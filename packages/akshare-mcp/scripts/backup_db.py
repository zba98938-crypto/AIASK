"""Export SQLite tables as JSON Lines in one read transaction."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "aiask-quant-core/src"))
from aiask_quant_core.maintenance import atomic_text_output, open_readonly, quote_identifier, report_path, table_names
from aiask_quant_core.runtime_paths import project_database_path, project_path, resolve_sqlite_path, runtime_path


def _destinations(output: Path, source: Path, names: list[str]) -> dict[str, Path]:
    paths = {}
    for name in names:
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            raise ValueError(f"invalid table filename: {name!r}")
        target = report_path(output / f"{name}.jsonl", source=source)
        if target.parent != output or target.name != f"{name}.jsonl" or target in paths.values():
            raise ValueError(f"ambiguous export target for table: {name!r}")
        paths[name] = target
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite-path", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--tables", default="all", help="all or comma-separated table names")
    args = parser.parse_args()

    source = project_database_path(args.sqlite_path) if args.sqlite_path else resolve_sqlite_path()
    output = project_path(args.output_dir) if args.output_dir else runtime_path("backups", "tables")
    with open_readonly(source) as conn:
        conn.execute("BEGIN")
        available = table_names(conn)
        selected = available
        if args.tables != "all":
            selected = [item.strip() for item in args.tables.split(",") if item.strip()]
            if not selected or not set(selected).issubset(available):
                parser.error("--tables must name existing tables")
        paths = _destinations(output, source, selected)
        for table, target in paths.items():
            cursor = conn.execute(f"SELECT * FROM {quote_identifier(table)}")
            columns = [column[0] for column in cursor.description]
            with atomic_text_output(target, source=source) as handle:
                for row in cursor:
                    handle.write(json.dumps(dict(zip(columns, row, strict=True)), ensure_ascii=False, default=str) + "\n")
            print(f"Backed up {table} -> {target}")


if __name__ == "__main__":
    main()

"""Read-only audit of the shipped core, market, vector and factory schema versions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from aiask_quant_core.storage.sqlite.schema_audit import audit_database


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="SQLite file to open read-only")
    args = parser.parse_args(argv)
    try:
        manifest = Path(__file__).resolve().parent.parent / "infrastructure" / "factory.v1.json"
        report = audit_database(args.db, factory=json.loads(manifest.read_bytes()))
    except (OSError, ValueError) as exc:
        report = {"ok": False, "blocking_reasons": ["factory_manifest_unavailable"], "detail": str(exc)}
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

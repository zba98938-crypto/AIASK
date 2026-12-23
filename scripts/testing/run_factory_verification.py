#!/usr/bin/env python3
"""核对一次孵化结果，默认使用只读模式，完整结果写入项目运行目录。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile


async def run_factory(*, dry_run: bool = True) -> dict:
    from strategy_factory.api.incubation import build_incubation_runtime
    from strategy_factory.runtime.default_bootstrap import ensure_default_runtime_services

    ensure_default_runtime_services()
    runtime = build_incubation_runtime(dry_run=dry_run)
    return await runtime.run_once(trigger="manual", dry_run=dry_run)


def write_report(path: Path, result: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete_on_close=False) as output:
        json.dump(result, output, indent=2, default=str, ensure_ascii=False)
        output.close()
        Path(output.name).replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", dest="execute", action="store_false", help="只读核对当前孵化状态")
    modes.add_argument("--execute", action="store_true", help="运行一次可写的孵化流程，可能更新模拟账户")
    parser.set_defaults(execute=False)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from _integration_paths import inject_source_paths, runtime_path

    inject_source_paths(Path(__file__).resolve().parents[2])
    from aiask_quant_core.storage import run_with_db_cleanup

    path = runtime_path("reports", "testing", "factory_run_result.json")
    result = run_with_db_cleanup(run_factory(dry_run=not args.execute))
    write_report(path, result)
    print(f"孵化核对结果 {result.get('status', 'unknown')}")
    print(f"完整报告 {path}")
    return 0 if result.get("status") == "completed" and not result.get("phase_failures") else 1


if __name__ == "__main__":
    raise SystemExit(main())

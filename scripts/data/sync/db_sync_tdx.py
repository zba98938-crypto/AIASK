#!/usr/bin/env python3
"""[已废弃] TDX 同步入口 — 已合并到 ``scripts/data/sync/db_sync.py``。

请改用统一脚本：

    python scripts/data/sync/db_sync.py --source tdx --full        # 等价于旧 db_sync_tdx --all
    python scripts/data/sync/db_sync.py --source tdx --type kline  # 等价于旧 db_sync_tdx --kline

为兼容旧调用方，本文件透传到统一脚本：
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path


LEGACY_OPTIONS = {
    "--all": ["--full"],
    "--stocks": ["--type", "stocks"],
    "--calendar": ["--type", "calendar"],
    "--kline": ["--type", "kline"],
}


def main() -> None:
    command = Path(__file__).resolve().with_name("db_sync.py")
    args = []
    for arg in sys.argv[1:]:
        args.extend(LEGACY_OPTIONS.get(arg, [arg]))
    args.extend(["--source", "tdx"])
    print(f"[db_sync_tdx.py] 已合并到 db_sync.py，自动转发: python {command.name} {' '.join(args)}")
    sys.argv[1:] = args
    runpy.run_path(str(command), run_name="__main__")


if __name__ == "__main__":
    main()

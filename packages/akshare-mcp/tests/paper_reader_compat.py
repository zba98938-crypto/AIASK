"""Compare historical and current paper readers on sealed P8 fixture copies."""

import asyncio
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tarfile
from tempfile import TemporaryDirectory

BASE = "e9ee2cc6162d9e6acc92743291292565d12e1dac"
ROOT = Path(__file__).resolve().parents[3]
SRC = Path("packages/aiask-quant-core/src")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def read(path, adapter):
    db = adapter(path=path, read_only=True)
    await db.initialize()
    try:
        conn = db.connection
        if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise ValueError("reader_not_readonly")
        conn.execute("BEGIN")
        accounts = conn.execute("select * from paper_accounts").fetchall()
        if len(accounts) != 1:
            raise ValueError("fixture_scope")
        sid = accounts[0]["strategy_id"]
        account = accounts[0]["id"]
        data = {
            "paper_accounts": [await db.get_paper_account_by_strategy(sid)],
            "paper_orders": await db.list_strategy_paper_orders(sid),
            "paper_trades": await db.list_strategy_paper_trades(sid, account),
            "paper_positions": await db.list_paper_positions(account),
            "paper_nav": await db.get_paper_nav_rows(account),
        }
        result = {}
        for table, rows in data.items():
            expected = sorted(
                digest(dict(row)) for row in conn.execute(f"SELECT * FROM {table}")
            )
            if expected != sorted(digest(row) for row in rows):
                raise ValueError("incomplete_read:" + table)
            result[table] = dict(count=len(rows), digest=digest(expected))
        return result
    finally:
        await db.close()


def worker(folder, src, deps):
    sys.path[:0] = [str(src)]
    sys.path.extend(deps)
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    records = {}
    for path in sorted(folder.glob("*/*.db")):
        records[path.relative_to(folder).as_posix()] = asyncio.run(
            read(path, SQLiteAdapter)
        )
    loaded = {}
    for name, module in list(sys.modules.items()):
        if name == "aiask_quant_core" or name.startswith("aiask_quant_core."):
            file = Path(module.__file__).resolve()
            loaded[file.relative_to(src).as_posix()] = checksum(file)
    print(
        json.dumps(
            dict(
                records=records,
                loaded=digest(loaded),
                reader=loaded["aiask_quant_core/storage/sqlite/paper_ledger.py"],
            )
        )
    )


def compare(bundle):
    bundle = bundle.resolve(strict=True)
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("paper_evidence.py")),
            "verify",
            str(bundle),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=90,
    )
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    deps = sorted({sysconfig.get_path(k) for k in ("purelib", "platlib")})
    with TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        archive = subprocess.check_output(
            ["git", "archive", "--format=tar", BASE, str(SRC)], cwd=ROOT
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            files.extractall(folder, filter="data")
        copies = folder / "copies"
        before = {}
        for kind in ("event", "factor"):
            (copies / kind).mkdir(parents=True)
            for name in ("pending.db", "committed.db", "restored.db", "paper.db"):
                path = copies / kind / name
                shutil.copyfile(bundle / kind / name, path)
                path.chmod(0o400)
                before[path] = manifest["chains"][kind]["files"][name]
        versions = []
        for src in (folder / SRC, ROOT / SRC):
            if any(checksum(path) != expected for path, expected in before.items()):
                raise ValueError("input_changed")
            raw = subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(Path(__file__).resolve()),
                    "--worker",
                    str(copies),
                    str(src),
                    *deps,
                ],
                cwd=folder,
                env={"HOME": str(folder), "TZ": "UTC"},
                timeout=60,
            )
            versions.append(json.loads(raw))
            if {p: checksum(p) for p in copies.glob("*/*")} != before:
                raise ValueError("snapshot_changed")
        old, new = versions
        if old["records"] != new["records"] or len(old["records"]) != 8:
            raise ValueError("reader_difference")
        return dict(
            baseline=BASE,
            python=sys.version.split()[0],
            business_accepted=0,
            mode="fixture_read_only",
            snapshots={str(p.relative_to(copies)): v for p, v in before.items()},
            baseline_reader=old["reader"],
            workspace_reader=new["reader"],
            baseline_modules=old["loaded"],
            workspace_modules=new["loaded"],
            records=new["records"],
        )


if __name__ == "__main__":
    if sys.argv[1] == "--worker":
        worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:])
    else:
        print(json.dumps(compare(Path(sys.argv[1])), indent=2, sort_keys=True))

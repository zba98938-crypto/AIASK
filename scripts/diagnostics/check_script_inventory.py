"""Check operational script coverage without importing or running the scripts."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = Path("docs/ops/scripts.md")
SUFFIXES = {".py", ".pyw", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd", ".sql", ".mjs", ".js", ".ts"}
FIELDS = (
    ("数据库", {"无", "只读", "查询", "初始化", "写入", "副本"}),
    ("文件", {"无", "写", "可写"}),
    ("网络", {"无", "本机", "外部", "可能联网"}),
    ("运行方式", {"单次", "循环", "常驻", "可常驻", "停机", "辅助", "归档", "构建"}),
)


def discover(root: Path) -> set[str]:
    """Inspect the checkout, including new untracked commands and historical helpers."""
    paths = set()
    for pattern in ("*", "packages/*/*", "scripts/**/*", "tools/**/*", "packages/*/scripts/**/*", "deploy/**/*"):
        for path in root.glob(pattern):
            if path == root / "conftest.py" or "__pycache__" in path.parts or not path.is_file():
                continue
            if path.suffix.lower() in SUFFIXES or (not path.suffix and path.stat().st_mode & 0o111):
                paths.add(path.relative_to(root).as_posix())
    return paths


def check(root: Path) -> tuple[int, list[str]]:
    expected = discover(root)
    seen = set()
    errors = []
    for number, line in enumerate((root / INVENTORY).read_text(encoding="utf-8").splitlines(), 1):
        if not line.startswith("| `"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 6 or not cells[0].endswith("`") or not cells[-1]:
            errors.append(f"{INVENTORY}:{number} 需要路径、四项分类和操作说明")
            continue
        name = cells[0][1:-1]
        if name in seen:
            errors.append(f"{INVENTORY}:{number} 重复路径 {name}")
        seen.add(name)
        for (label, choices), value in zip(FIELDS, cells[1:5], strict=True):
            if value not in choices:
                errors.append(f"{INVENTORY}:{number} {name} {label}分类无效 {value!r}")
    errors.extend(f"未登记 {name}" for name in sorted(expected - seen))
    errors.extend(f"路径已失效 {name}" for name in sorted(seen - expected))
    if not expected:
        errors.append("未找到脚本，请从源码检出运行")
    return len(expected), errors


def check_migration(root: Path) -> list[str]:
    """Use the published migration table, not a second list of retired paths."""
    table = root / "docs/ops/entrypoint-migration.md"
    errors = []
    retired = set()
    for number, line in enumerate(table.read_text(encoding="utf-8").splitlines(), 1):
        if not line.startswith("| `"):
            continue
        fields = [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        if len(fields) != 2 or not all(fields):
            errors.append(f"{table}:{number} 入口映射格式无效")
            continue
        old, command = fields
        if old in retired or (root / old).exists():
            errors.append(f"重复或重新出现的旧入口 {old}")
        retired.add(old)
        args = command.split()
        if args[0] == "-m":
            matches = list(root.glob(f"packages/*/src/{args[1].replace('.', '/')}.py")) if len(args) > 1 else []
            valid = len(matches) == 1 and matches[0].is_file()
        else:
            path = root / args[0]
            valid = path.is_dir() if args[0].endswith("/") else path.is_file()
        if not valid:
            errors.append(f"{table}:{number} 迁移目标失效 {command}")
    if not retired:
        errors.append(f"{table} 缺少入口映射")
    return errors


def main() -> int:
    count, errors = check(ROOT)
    errors.extend(check_migration(ROOT))
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"{count} 个脚本均有唯一记录，四项分类完整。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import json
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any
import logging

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _integration_paths import project_path

logger = logging.getLogger(__name__)


def _include_paths(workspace: Path) -> list[str]:
    """Follow the installation manifest, including commands outside package src/."""
    paths = [
        "CLAUDE.md", "README.md", "Makefile", "pyproject.toml", "pytest.ini", "conftest.py",
        "scripts", "tools", "deploy", "docs/README.md", "docs/architecture", "docs/ops",
        "docs/specs", "docs/factory-architecture", "docs/superpowers/plans",
    ]
    paths.extend(p.name for p in sorted(workspace.glob("*.sh")))
    manifest = workspace / "pyproject.toml"
    if manifest.is_file():
        config = tomllib.loads(manifest.read_text(encoding="utf-8"))
        for package in config.get("tool", {}).get("hermes-aiask", {}).get("package_order", []):
            if Path(package).parent != Path("packages") or Path(package).name == "..":
                raise ValueError(f"Invalid package path: {package}")
            base = workspace / package
            paths.extend(f"{package}/{item}" for item in ("pyproject.toml", "src", "tests"))
            if (base / "scripts").is_dir():
                paths.append(f"{package}/scripts")
            paths.extend(p.relative_to(workspace).as_posix() for p in sorted(base.glob("*.py")))
    return paths


ALLOWED_SUFFIXES = {
    ".cfg",
    ".css",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".jsx",
    ".md",
    ".mjs",
    ".py",
    ".ps1",
    ".sh",
    ".sql",
    ".rs",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
}

EXCLUDED_DIR_NAMES = {
    ".aiask-local",
    ".worktrees",
    ".superpowers",
    ".aiask_backups",
    ".benchmarks",
    ".claude",
    ".codex",
    ".git",
    ".kiro",
    ".mcp_cache",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".vscode",
    "__pycache__",
    "artifacts",
    "cache",
    "data",
    "dist",
    "logs",
    "node_modules",
    "playwright-report",
    "red-team-reports",
    "reports",
    "target",
    "test-results",
    "vendor",
    "venv",
}

EXCLUDED_FILE_PREFIXES = (
    ".env",
    ".DS_Store",
)

MAX_FILE_BYTES = 2_000_000


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError as _swallowed:
        logger.warning("scripts/code_graph/build_aiask_graphify_corpus.py:103: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        return False
    return True


def _assert_safe_clean_target(target: Path, workspace: Path) -> None:
    resolved = target.resolve()
    workspace = workspace.resolve()
    if resolved == workspace or resolved == workspace.parent or resolved == Path.home():
        raise ValueError(f"Refusing to clean unsafe output directory: {resolved}")
    if _is_inside(resolved, workspace):
        rel = resolved.relative_to(workspace)
        marker = resolved / "CORPUS_MANIFEST.json"
        if (len(rel.parts) < 2 or rel.parts[0] != "reports" or not marker.is_file()
                or marker.is_symlink() or json.loads(marker.read_text(encoding="utf-8")).get("corpus") != str(resolved)):
            raise ValueError(f"Refusing to clean an unmanaged corpus: {resolved}")
        return
    raise ValueError(f"Refusing to clean output outside workspace reports: {resolved}")


def _is_allowed_file(path: Path, workspace: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    parts = path.relative_to(workspace).parts
    # scripts/data is source code, unlike generated data directories elsewhere.
    dirs = parts[2:-1] if parts[:2] == ("scripts", "data") else parts[:-1]
    if any(part in EXCLUDED_DIR_NAMES for part in dirs):
        return False
    if path.name.startswith(EXCLUDED_FILE_PREFIXES):
        return False
    if path.name != "Makefile" and path.suffix.lower() not in ALLOWED_SUFFIXES:
        return False
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return False
    except OSError as _swallowed:
        logger.warning("scripts/code_graph/build_aiask_graphify_corpus.py:136: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        return False
    return True


def _iter_files(root: Path, workspace: Path):
    if root.is_file():
        if _is_allowed_file(root, workspace):
            yield root
        return
    for path in root.rglob("*"):
        if path.is_dir():
            continue
        if _is_allowed_file(path, workspace):
            yield path


def build_corpus(workspace: Path, out_dir: Path, *, clean: bool = False) -> dict[str, Any]:
    workspace = workspace.resolve()
    out_dir = project_path(out_dir, name="--out")
    if clean and out_dir.exists():
        _assert_safe_clean_target(out_dir, workspace)
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    copied: list[dict[str, Any]] = []
    skipped_missing: list[str] = []
    seen: set[str] = set()
    total_bytes = 0

    include_paths = _include_paths(workspace)
    for item in include_paths:
        source = workspace / item
        if source.resolve() != source:
            continue
        if not source.exists():
            skipped_missing.append(item)
            continue
        if not _is_inside(source, workspace) or source.is_relative_to(out_dir):
            continue
        for file_path in _iter_files(source, workspace):
            if file_path.is_relative_to(out_dir):
                continue
            rel = _relative(file_path, workspace)
            if rel in seen:
                continue
            seen.add(rel)
            dest = project_path(out_dir / rel, name="corpus file")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file_path, dest)
            size = file_path.stat().st_size
            total_bytes += size
            copied.append({"path": rel, "bytes": size})

    summary = {
        "workspace": str(workspace),
        "corpus": str(out_dir),
        "files": len(copied),
        "bytes": total_bytes,
        "include_paths": include_paths,
        "skipped_missing": skipped_missing,
        "copied": copied,
    }
    project_path(out_dir / "CORPUS_MANIFEST.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a bounded, secret-safe AIASK corpus for Graphify.")
    parser.add_argument("--workspace", default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", required=True)
    parser.add_argument("--clean", action="store_true")
    args = parser.parse_args()

    summary = build_corpus(Path(args.workspace), Path(args.out), clean=args.clean)
    print(json.dumps({k: v for k, v in summary.items() if k != "copied"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

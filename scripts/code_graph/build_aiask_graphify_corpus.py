import argparse
from hashlib import sha256
import json
import logging
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _integration_paths import inject_source_paths, project_directory, project_path
from code_graph._outputs import output_directory

inject_source_paths(Path(__file__).resolve().parents[2])
from aiask_quant_core.checkout import git_output

logger = logging.getLogger(__name__)


def package_sources(workspace: Path) -> dict[str, str]:
    """Read the *selected checkout's* ordered package list, never the launcher's."""
    manifest = workspace / "pyproject.toml"
    if not manifest.is_file():
        return {}  # A manually supplied graph may be from an unversioned fixture.
    if manifest.is_symlink():
        raise ValueError("Linked package manifest")
    config = tomllib.loads(manifest.read_text(encoding="utf-8"))
    order = config.get("tool", {}).get("hermes-aiask", {}).get("package_order", [])
    sources: dict[str, str] = {}
    for package in order:
        if not re.fullmatch(r"packages/[a-zA-Z0-9][a-zA-Z0-9_-]*", package):
            raise ValueError(f"Invalid package path: {package}")
        name = Path(package).name
        if name in {"core", "cli", "docs", "tests"} or name in sources:
            raise ValueError(f"Reserved or duplicate package: {name}")
        for child in ("pyproject.toml", "src"):
            path = workspace / package / child
            if path.resolve() != path:
                raise ValueError(f"Linked package source: {path}")
        sources[name] = f"{package}/src/"
    return sources


def _include_paths(workspace: Path) -> list[str]:
    """Follow the installation manifest, including commands outside package src/."""
    paths = [
        "CLAUDE.md", "README.md", "Makefile", "pyproject.toml", "pytest.ini", "conftest.py",
        "scripts", "tools", "deploy", "docs/README.md", "docs/architecture", "docs/ops",
        "docs/development", "docs/research",
    ]
    paths = [item for item in paths if (workspace / item).exists()]
    paths.extend(p.name for p in sorted(workspace.glob("*.sh")))
    for prefix in package_sources(workspace).values():
        package = prefix.removesuffix("/src/")
        base = workspace / package
        paths.extend(f"{package}/{item}" for item in ("pyproject.toml", "src", "tests", "scripts") if (base / item).exists())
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


def _assert_safe_clean_target(target: Path, workspace: Path) -> None:
    resolved = target.resolve()
    marker = resolved / "CORPUS_MANIFEST.json"
    scratch = project_directory() / ".aiask-local/evidence/code-graph/scratch"
    if (scratch not in resolved.parents or workspace.is_relative_to(resolved)
            or not marker.is_file() or marker.is_symlink()):
        raise ValueError(f"Refusing to clean an unmanaged corpus: {resolved}")
    data = json.loads(marker.read_text(encoding="utf-8"))
    if data.get("corpus") != str(resolved) or data.get("workspace") != str(workspace):
        raise ValueError(f"Corpus belongs to another workspace: {resolved}")
    expected = {row["path"]: row["sha256"] for row in data["copied"]}
    directories = {d for item in expected for d in Path(item).parents}
    for path in resolved.rglob("*"):
        name = path.relative_to(resolved)
        if path.is_symlink() or (path.is_dir() and name not in directories):
            raise ValueError(f"Unmanaged path in corpus: {name}")
        if path == marker or path.is_dir():
            continue
        if not path.is_file() or expected.pop(name.as_posix(), None) != sha256(path.read_bytes()).hexdigest():
            raise ValueError(f"Unmanaged or changed file in corpus: {name}")
    if expected:
        raise ValueError("Incomplete corpus")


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
    except OSError as exc:
        logger.warning("Skipping unreadable corpus file %s: %s", path, exc)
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


def _check_coverage(workspace: Path, tracked: set[str], copied: set[str]) -> None:
    sources = package_sources(workspace)
    if not sources or "pyproject.toml" not in copied:
        raise ValueError("Missing tracked package manifest or package_order")
    for package, prefix in sources.items():
        expected = {p for p in tracked if p.startswith(prefix) and p.endswith(".py")}
        if not expected or f"packages/{package}/pyproject.toml" not in copied:
            raise ValueError(f"Missing package manifest or Python sources: {package}")
        if missing := expected - copied:
            raise ValueError(f"Incomplete Python corpus: {sorted(missing)}")


def build_corpus(workspace: Path, out_dir: Path, *, clean: bool = False, tracked_only: bool = False) -> dict[str, Any]:
    workspace = project_path(workspace.resolve(), name="--workspace")
    tracked = None
    if tracked_only:
        tracked = set(git_output(workspace, "ls-files", "-z").split("\0"))
    out_dir = output_directory(out_dir, clean_corpus=clean)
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
        if not source.is_relative_to(workspace) or source.is_relative_to(out_dir):
            continue
        for file_path in _iter_files(source, workspace):
            if file_path.is_relative_to(out_dir):
                continue
            rel = _relative(file_path, workspace)
            if rel in seen or (tracked is not None and rel not in tracked):
                continue
            seen.add(rel)
            dest = project_path(out_dir / rel, name="corpus file")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file_path, dest)
            size = file_path.stat().st_size
            total_bytes += size
            copied.append({"path": rel, "bytes": size, "sha256": sha256(dest.read_bytes()).hexdigest()})

    if tracked is not None:
        _check_coverage(workspace, tracked, seen)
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
    parser.add_argument("--tracked-only", action="store_true", help="Require complete, tracked package sources.")
    args = parser.parse_args()

    summary = build_corpus(Path(args.workspace), Path(args.out), clean=args.clean, tracked_only=args.tracked_only)
    print(json.dumps({k: v for k, v in summary.items() if k != "copied"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

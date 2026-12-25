"""Publish a complete, offline code graph for one clean Git revision."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from uuid import uuid4

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]

sys.path.insert(0, str(SCRIPT_DIR.parent))
from _integration_paths import inject_source_paths, project_path

inject_source_paths(REPO_ROOT)
from aiask_quant_core.checkout import clean_revision, graph_storage


def _run(workspace: Path, script: str, *arguments: str | Path) -> None:
    temp = project_path(workspace / ".aiask-local/tmp", name="graph build temp")
    cache = project_path(workspace / ".aiask-local/cache", name="graph build cache")
    uv_cache = project_path(cache / "uv", name="uv cache")
    temp.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {**os.environ, "TMP": str(temp), "TEMP": str(temp), "TMPDIR": str(temp),
           "XDG_CACHE_HOME": str(cache), "UV_CACHE_DIR": str(uv_cache), "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, "-B", SCRIPT_DIR / script, *arguments], cwd=workspace, env=env, check=True)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, result: dict[str, Any]) -> None:
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def _managed_files(run: Path) -> list[str]:
    return sorted(p.relative_to(run).as_posix() for p in run.rglob("*") if p != run / "RUN_SUMMARY.json")


def _assert_safe_clean_target(run: Path) -> None:
    marker = run / "RUN_SUMMARY.json"
    if not marker.is_file() or marker.is_symlink():
        raise ValueError(f"Refusing to clean an unmanaged graph run: {run}")
    saved = _read_json(marker)
    if (saved.get("run_dir") != str(run) or saved.get("managed_files") != _managed_files(run)
            or any(p.is_symlink() for p in run.rglob("*"))):
        raise ValueError(f"Refusing to clean modified or unmanaged graph output: {run}")


def _publish(staging: Path, target: Path, *, clean: bool) -> None:
    if not target.exists():
        staging.rename(target)
        return
    if not clean:
        raise FileExistsError(f"Output already exists: {target}. Use --clean for a managed run.")
    _assert_safe_clean_target(target)
    # Keep the previous run intact until every new artifact has been verified.
    previous = target.with_name(f".previous-{uuid4().hex}")
    target.rename(previous)
    try:
        staging.rename(target)
    except BaseException:
        previous.rename(target)
        raise
    shutil.rmtree(previous)


def _build(args, workspace: Path, run: Path, staging: Path, provenance: dict[str, Any]) -> None:
    strict = provenance["source_state"] == "clean"
    corpus = project_path(args.corpus, name="--corpus") if args.corpus else staging / "corpus"
    if args.corpus and (not corpus.is_relative_to(workspace) or run.is_relative_to(corpus) or corpus.is_relative_to(run)):
        raise ValueError("A supplied --corpus must be inside the workspace and separate from --out")
    if not corpus.exists():
        _run(workspace, "build_aiask_graphify_corpus.py", "--workspace", workspace, "--out", corpus,
             *(["--tracked-only"] if strict else []))
    elif not corpus.is_dir():
        raise ValueError("--corpus must be a directory")
    encoded = json.dumps(provenance)
    graph = project_path(args.graph, name="--graph") if args.graph else staging / "graphify-out/graph.json"
    if args.graph:
        if graph.is_relative_to(run):
            raise ValueError("Output would replace the supplied --graph")
    else:
        _run(workspace, "run_graphify_ast.py", "--corpus", corpus, "--out", graph.parent,
             "--engine", args.engine, "--provenance", encoded)
    curated = run / "curated"
    _run(workspace, "curate_aiask_graph.py", "--graph", graph, "--out", staging / "curated",
         "--workspace", workspace, "--published-dir", curated, "--quiet", "--provenance", encoded)
    report = _read_json(staging / "curated/CURATED_SUMMARY.json")
    summary = {
        "workspace": str(workspace), "run_dir": str(run), "provenance": provenance,
        "corpus": str(corpus if args.corpus else run / "corpus"),
        "graph_json": str(graph if args.graph else run / "graphify-out/graph.json"),
        "curated": str(curated), "curated_summary": str(curated / "CURATED_SUMMARY.json"),
        "curated_report": str(curated / "CURATED_REPORT.md"), "endpoint_map": str(curated / "endpoint-map.json"),
        "counts": {
            "original": report["original"], "core": report["core"],
            "endpoint_map": {k: v for k, v in report["endpoint_map"].items() if k.endswith("_count")},
        },
    }
    if not args.keep_corpus and not args.corpus:
        shutil.rmtree(corpus)
        summary["corpus_removed"] = True
    elif not args.corpus:
        manifest = corpus / "CORPUS_MANIFEST.json"
        _save(manifest, {**_read_json(manifest), "corpus": str(run / "corpus")})
    summary["managed_files"] = _managed_files(staging)
    summary["sha256"] = {
        name: sha256((staging / "curated" / name).read_bytes()).hexdigest()
        for name in ("core.graph.json", "endpoint-map.json", "CURATED_SUMMARY.json")
    }
    _save(staging / "RUN_SUMMARY.json", summary)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(REPO_ROOT))
    parser.add_argument("--out", default="", help="Select a managed run directory for an explicit import.")
    parser.add_argument("--corpus", default="", help="Use a separate corpus, which will never be removed.")
    parser.add_argument("--graph", default="", help="Curate a supplied graph as an unverified import.")
    parser.add_argument("--engine", choices=("python", "graphify"), default="python")
    parser.add_argument("--clean", action="store_true", help="Replace only a managed run after successful extraction.")
    parser.add_argument("--keep-corpus", action="store_true")
    args = parser.parse_args()

    workspace = project_path(Path(args.workspace).resolve(), name="--workspace")
    storage = project_path(graph_storage(workspace), name="graph storage")
    imported = bool(args.graph or args.corpus or args.engine != "python")
    identity = {"source_state": "imported"} if imported else clean_revision(workspace)
    provenance = {
        **identity, "format_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine": "external" if args.graph else args.engine,
    }
    parent = storage / "imports" if imported else storage
    default = parent / (uuid4().hex if imported else identity["revision"])
    run = project_path(args.out, name="--out") if args.out else default
    if (parent.resolve() != parent or run.parent != parent or (not imported and run != default)
            or (args.out and Path(args.out).expanduser().absolute() != run)):
        parser.error("--out must name a direct managed run inside the project's code-graph evidence directory")
    if run.exists():
        if not args.clean:
            parser.error("Output already exists. Use --clean to rebuild a managed graph.")
        _assert_safe_clean_target(run)
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".build-") as temp:
        staging = Path(temp) / "run"
        staging.mkdir()
        _build(args, workspace, run, staging, provenance)
        if not imported and clean_revision(workspace) != identity:
            raise ValueError("Checked-out revision changed during graph extraction")
        _publish(staging, run, clean=args.clean)
    print((run / "RUN_SUMMARY.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()

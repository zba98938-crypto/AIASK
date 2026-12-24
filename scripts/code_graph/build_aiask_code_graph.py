import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]

sys.path.insert(0, str(SCRIPT_DIR.parent))
from _integration_paths import project_path


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _run(command: list[str], *, cwd: Path) -> None:
    print("+ " + " ".join(f'"{part}"' if " " in part else part for part in command), flush=True)
    # Graph tools have their own build workspace and never open the trading DB.
    temp = project_path(cwd / ".aiask-local/tmp", name="graph build temp")
    cache = project_path(cwd / ".aiask-local/cache", name="graph build cache")
    uv_cache = project_path(cache / "uv", name="uv cache")
    temp.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {**os.environ, "TMP": str(temp), "TEMP": str(temp), "TMPDIR": str(temp),
           "XDG_CACHE_HOME": str(cache), "UV_CACHE_DIR": str(uv_cache), "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run(command, cwd=str(cwd), env=env, check=True)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _assert_safe_clean_target(target: Path, workspace: Path) -> None:
    resolved = target.resolve()
    code_graph_root = workspace.resolve() / "reports" / "code-graph"
    marker = resolved / "RUN_SUMMARY.json"
    if (resolved.parent != code_graph_root or not marker.is_file() or marker.is_symlink()
            or _read_json(marker).get("run_dir") != str(resolved)):
        raise ValueError(f"Refusing to clean an unmanaged graph run: {resolved}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the AIASK Graphify code graph and curated subgraphs.")
    parser.add_argument("--workspace", default=str(REPO_ROOT))
    parser.add_argument("--out", default="")
    parser.add_argument("--corpus", default="", help="Use an existing corpus or build one at a new path. Always keep it.")
    parser.add_argument("--graph", default="", help="Existing Graphify graph.json to curate instead of extracting.")
    parser.add_argument("--graphify-package", default="graphifyy")
    parser.add_argument("--clean", action="store_true", help="Clean the selected run under reports/code-graph before building.")
    parser.add_argument("--keep-corpus", action="store_true")
    args = parser.parse_args()

    workspace = project_path(Path(args.workspace).resolve(), name="--workspace")
    run_dir = project_path(args.out or workspace / "reports/code-graph" / _timestamp(), name="--out")
    corpus = project_path(args.corpus or run_dir / "corpus", name="--corpus")
    graph_json = Path(args.graph).resolve() if args.graph else run_dir / "graphify-out/graph.json"
    for name, directory in (("--out", run_dir), ("--corpus", corpus)):
        if workspace not in directory.resolve().parents:
            parser.error(f"{name} must be a directory inside the workspace")
    if args.corpus and (run_dir.is_relative_to(corpus) or corpus.is_relative_to(run_dir)):
        parser.error("--out and a supplied --corpus must be separate directories")
    if args.clean and run_dir.exists():
        _assert_safe_clean_target(run_dir, workspace)
        if args.graph and graph_json.is_relative_to(run_dir):
            parser.error("--clean would delete the supplied --graph")
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    graphify_out = project_path(run_dir / "graphify-out")
    curated_out = project_path(run_dir / "curated")
    corpus_builder = SCRIPT_DIR / "build_aiask_graphify_corpus.py"
    graphify_runner = SCRIPT_DIR / "run_graphify_ast.py"
    curator = SCRIPT_DIR / "curate_aiask_graph.py"

    # The automatic cleanup only owns a directory created by this invocation.
    if not args.corpus or not corpus.exists():
        corpus.mkdir(parents=True, exist_ok=False)
        _run([sys.executable, str(corpus_builder), "--workspace", str(workspace), "--out", str(corpus)], cwd=workspace)
    elif not corpus.is_dir():
        parser.error("--corpus must be a directory")

    if not args.graph:
        uvx = shutil.which("uvx")
        if not uvx:
            raise RuntimeError("uvx is required to run Graphify. Install uv/uvx or pass --graph to curate an existing graph.")
        _run(
            [
                uvx,
                "--from",
                args.graphify_package,
                "python",
                str(graphify_runner),
                "--corpus",
                str(corpus),
                "--out",
                str(graphify_out),
            ],
            cwd=workspace,
        )

    _run(
        [
            sys.executable,
            str(curator),
            "--graph",
            str(graph_json),
            "--out",
            str(curated_out),
            "--workspace",
            str(workspace),
            "--quiet",
        ],
        cwd=workspace,
    )

    summary = {
        "workspace": str(workspace),
        "run_dir": str(run_dir),
        "corpus": str(corpus),
        "graph_json": str(graph_json),
        "curated": str(curated_out),
        "curated_summary": str(curated_out / "CURATED_SUMMARY.json"),
        "curated_report": str(curated_out / "CURATED_REPORT.md"),
        "endpoint_map": str(curated_out / "endpoint-map.json"),
    }
    curated_summary_path = curated_out / "CURATED_SUMMARY.json"
    if curated_summary_path.exists():
        curated_summary = _read_json(curated_summary_path)
        summary["counts"] = {
            "original": curated_summary.get("original"),
            "core": curated_summary.get("core"),
            "endpoint_map": {
                key: curated_summary.get("endpoint_map", {}).get(key)
                for key in ("endpoint_count", "matched_count", "server_only_count", "desktop_only_count")
            },
        }
    if not args.keep_corpus and not args.corpus:
        shutil.rmtree(corpus)
        summary["corpus_removed"] = True

    project_path(run_dir / "RUN_SUMMARY.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

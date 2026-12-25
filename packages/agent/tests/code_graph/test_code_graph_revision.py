"""A clean checkout and its own complete graph must match, even in linked worktrees."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from aiask_agent.code_graph import query_code_graph
from aiask_agent.tools.policy import ToolPolicy
from aiask_quant_core.testing import checkout_root

BUILDER = checkout_root(__file__) / "scripts/code_graph/build_aiask_code_graph.py"


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Graph Test", "-c", "user.email=graph@example.invalid",
         "-c", "commit.gpgsign=false", *args], cwd=root, text=True, timeout=15,
    ).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "离线项目"
    root.mkdir()
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.delenv("AIASK_CODE_GRAPH_DIR", raising=False)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    git(root, "init", "-q")
    files = {
        ".gitignore": ".aiask-local/\n.worktrees/\n",
        "pyproject.toml": '[tool.hermes-aiask]\npackage_order=["packages/agent","packages/other"]\n',
        "packages/agent/pyproject.toml": '[project.scripts]\naiask="aiask_agent.cli:main"\n',
        "packages/agent/src/aiask_agent/cli.py": "from other import add\ndef main(): return add(1)\n",
        "packages/agent/src/aiask_agent/factory_worker.py": 'if __name__ == "__main__": pass\n',
        "packages/agent/src/aiask_agent/routes/tasks.py": (
            '@router.api_route(\n    "/v1/tasks", methods=["GET", "POST"]\n)\n'
            'async def tasks(): pass\n'
        ),
        "packages/other/pyproject.toml": '[project]\nname="other"\n',
        "packages/other/src/other/__init__.py": "def add(x): return x + 1\n",
        "packages/other/src/other/__main__.py": "from . import add\nadd(2)\n",
        "reports/code-graph/legacy/curated/core.graph.json": '{"nodes":[],"links":[]}',
    }
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    return root


def build(root, *args):
    return subprocess.run(
        [sys.executable, "-B", str(BUILDER), "--workspace", str(root), "--engine", "python", *args],
        cwd=root, capture_output=True, text=True, timeout=30,
    )


def query(root, **kwargs):
    return query_code_graph(kwargs, policy=ToolPolicy("general_full", True, (str(root),)))


def unavailable(root, **kwargs):
    response = query(root, **kwargs)
    assert not response["success"] and response["error_code"] == "CODE_GRAPH_UNAVAILABLE", response
    assert response["data"] is None


def evidence(root):
    return root / ".aiask-local/evidence/code-graph" / git(root, "rev-parse", "HEAD")


def test_existing_historical_report_is_only_available_explicitly(repo):
    unavailable(repo)
    assert query(repo, graph_dir="reports/code-graph/legacy")["success"]


def test_make_code_graph_with_posix_default_shell(repo, monkeypatch):
    """Exercise the actual Make recipe with a non-Bash /bin/sh, as on Ubuntu."""
    root = checkout_root(__file__)
    core = Path("packages/aiask-quant-core/src/aiask_quant_core")
    for path in (Path("Makefile"), Path("scripts/project_runtime.sh"), Path("scripts/_integration_paths.py"),
                 core / "runtime_paths.py", core / "checkout.py"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / path, repo / path)
    (repo / core / "__init__.py").touch()
    shutil.copytree(root / "scripts/code_graph", repo / "scripts/code_graph", ignore=shutil.ignore_patterns("__pycache__"))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "install graph launcher")
    for key in ("AIASK_RUNTIME_HOME", "AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH", "MAKEFLAGS", "MAKELEVEL"):
        monkeypatch.delenv(key, raising=False)
    shell = shutil.which("dash") or "/bin/sh"
    result = subprocess.run(
        ["make", "-f", "-", "-f", "Makefile", "code-graph", f"PY={sys.executable}"],
        input=f"SHELL := {shell}\n", cwd=repo, text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert query(repo)["data"]["provenance"]["revision"] == git(repo, "rev-parse", "HEAD")
    assert git(repo, "status", "--porcelain") == ""


def test_offline_graph_covers_packages_cli_routes_and_imports(repo):
    proc = build(repo)
    assert proc.returncode == 0, proc.stderr
    run = evidence(repo)
    summary = json.loads((run / "RUN_SUMMARY.json").read_text())
    curated = run / "curated"
    graph = json.loads((curated / "core.graph.json").read_text())
    provenance = summary["provenance"]
    assert provenance["revision"] == git(repo, "rev-parse", "HEAD")
    assert provenance["tree"] == git(repo, "rev-parse", "HEAD^{tree}")
    assert provenance["source_state"] == "clean"
    assert datetime.fromisoformat(provenance["generated_at"]).utcoffset() == timedelta(0)
    assert graph["graph"]["provenance"] == provenance
    result = query(repo)
    assert result["success"], result
    data = result["data"]
    assert data["provenance"] == provenance
    assert data["core"] == {"nodes": len(graph["nodes"]), "edges": len(graph["links"])}
    assert set(data["packages"]) == {"agent", "other"}
    assert set(data["cli"]["console_scripts"]) == {"aiask"}
    assert set(data["cli"]["modules"]) == {"aiask_agent.factory_worker", "other"}
    assert any(link["relation"] == "imports" and link["target"].startswith("other.add:")
               for link in graph["links"])
    matches = query(repo, action="endpoint", query="tasks")["data"]["matches"]
    assert {item["method"] for item in matches[0]["server"]} == {"GET", "POST"}
    assert not (run / "corpus").exists()
    assert all(Path(path).is_file() for path in data["outputs"].values())
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("change", ["staged", "untracked", "tracked", "new_commit"])
def test_default_never_falls_back_or_publishes_dirty_graphs(repo, change):
    proc = build(repo)
    assert proc.returncode == 0, proc.stderr
    run = evidence(repo)
    before = (run / "RUN_SUMMARY.json").read_bytes()
    target = repo / ("new.py" if change == "untracked" else "packages/agent/src/aiask_agent/cli.py")
    target.write_text("def main(): return 8\n")
    if change in {"staged", "new_commit"}:
        git(repo, "add", ".")
    if change == "new_commit":
        git(repo, "commit", "-qm", "new code")
    else:
        assert build(repo, "--clean").returncode != 0
    unavailable(repo)
    assert (run / "RUN_SUMMARY.json").read_bytes() == before


@pytest.mark.parametrize("artifact", ["core.graph.json", "CURATED_SUMMARY.json", "endpoint-map.json"])
def test_provenance_mismatch_and_linked_artifacts_are_unavailable(repo, artifact):
    proc = build(repo)
    assert proc.returncode == 0, proc.stderr
    target = evidence(repo) / "curated" / artifact
    original = target.read_bytes()
    content = json.loads(original)
    meta = content["graph"] if artifact == "core.graph.json" else content
    meta["provenance"]["revision"] = "a" * 40
    target.write_text(json.dumps(content))
    unavailable(repo)
    other = repo.parent / "another.json"
    other.write_bytes(original)
    target.unlink()
    target.symlink_to(other)
    unavailable(repo)
    unavailable(repo, graph_dir=str(target.parent))


@pytest.mark.parametrize("change", ["missing_package", "missing_cli", "omitted_file"])
def test_partial_manifest_or_unresolved_console_target_is_rejected(repo, change):
    if change == "missing_package":
        (repo / "packages/other/pyproject.toml").unlink()
    elif change == "missing_cli":
        (repo / "packages/agent/src/aiask_agent/cli.py").unlink()
    else:
        (repo / "packages/other/src/other/huge.py").write_text("#" * 2_000_001)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", change)
    assert build(repo).returncode != 0
    assert not evidence(repo).exists()
    unavailable(repo)


def test_checkout_can_use_shared_revision_storage_without_reading_the_outer_sources(repo, monkeypatch):
    branch = repo / ".worktrees/branch"
    git(repo, "worktree", "add", "-q", "--detach", str(branch))
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(branch))
    (repo / "pyproject.toml").write_text("invalid")
    proc = build(branch)
    assert proc.returncode == 0, proc.stderr
    assert (evidence(repo) / "curated/core.graph.json").is_file()
    assert not (branch / ".aiask-local/evidence/code-graph").exists()
    assert query(branch)["success"]
    unavailable(repo)


def test_no_automatic_selection_outside_git_or_through_an_explicit_link(repo):
    legacy = repo / "reports/code-graph/legacy"
    unavailable(legacy)
    foreign = repo.parent / "other"
    foreign.mkdir()
    (foreign / "core.graph.json").write_text('{"nodes": [], "links": []}')
    link = repo / ".aiask-local/linked"
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(foreign, target_is_directory=True)
    unavailable(repo, graph_dir=str(link))
    unavailable(repo, graph_dir=str(foreign))


def test_clean_keeps_unmanaged_files_and_replaces_only_its_own_run(repo):
    assert build(repo).returncode == 0
    assert build(repo, "--clean").returncode == 0
    original = evidence(repo) / "notes"
    original.write_text("keeper")
    assert build(repo, "--clean").returncode != 0
    assert original.read_text() == "keeper"
    assert query(repo)["success"]


@pytest.mark.parametrize("change", ["summary", "route", "link", "version", "missing"])
def test_incomplete_or_modified_run_never_looks_current(repo, change):
    assert build(repo).returncode == 0
    run = evidence(repo)
    target = run / "curated" / {
        "summary": "CURATED_SUMMARY.json", "route": "endpoint-map.json", "link": "core.graph.json",
        "version": "../RUN_SUMMARY.json", "missing": "core.graph.json",
    }[change]
    if change == "missing":
        target.unlink()
    else:
        data = json.loads(target.read_bytes())
        if change == "summary":
            data["cli"]["console_scripts"].clear()
        elif change == "route":
            data["endpoints"][0]["path"] = "/wrong"
        elif change == "link":
            data["links"][0]["source"] = "no_such_node"
        else:
            data["provenance"]["format_version"] += 1
        target.write_text(json.dumps(data))
    unavailable(repo)


def test_declared_cli_target_must_be_callable_even_when_module_exists(repo):
    manifest = repo / "packages/agent/pyproject.toml"
    manifest.write_text('[project.scripts]\naiask="aiask_agent.cli:missing"\n')
    git(repo, "commit", "-qam", "unbound console script")
    result = build(repo)
    assert result.returncode != 0 and "aiask_agent.cli:missing" in result.stderr
    assert not evidence(repo).exists()


def test_affected_function_lists_direct_and_reexported_console_scripts(repo):
    base = repo / "packages/agent"
    (base / "src/aiask_agent/server.py").write_text("from .cli import main as run\n")
    (base / "pyproject.toml").write_text(
        '[project.scripts]\naiask="aiask_agent.cli:main"\nsecond="aiask_agent.server:run"\n'
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "reexport")
    result = build(repo)
    assert result.returncode == 0, result.stderr
    affected = query(repo, action="affected", node="aiask_agent.cli.main:2", depth=1)
    names = {row["node"]["label"] for row in affected["data"]["nodes"]}
    assert {"aiask", "second"} <= names


def test_missing_package_graph_is_not_advertised_as_a_current_output(repo):
    assert build(repo).returncode == 0
    (evidence(repo) / "curated/agent.graph.json").unlink()
    unavailable(repo)


def child(repo, script, *args):
    return subprocess.run(
        [sys.executable, "-B", str(BUILDER.with_name(script)), *args],
        cwd=repo, capture_output=True, text=True, timeout=30,
    )


@pytest.mark.parametrize("script", ["curate_aiask_graph.py", "run_graphify_ast.py", "build_aiask_graphify_corpus.py"])
def test_standalone_helpers_cannot_write_to_historical_directories(repo, script):
    output = repo / "reports/code-graph/legacy/curated"
    source = output / "core.graph.json"
    before = source.read_bytes()
    args = {
        "curate_aiask_graph.py": ["--graph", str(source)],
        "run_graphify_ast.py": ["--corpus", str(repo / "packages/agent")],
        "build_aiask_graphify_corpus.py": ["--workspace", str(repo)],
    }
    result = child(repo, script, "--out", str(output), *args[script])
    assert source.read_bytes() == before
    assert list(output.iterdir()) == [source]
    assert result.returncode != 0


def test_helper_cannot_replace_a_published_corpus_or_drop_scratch_files(repo):
    assert build(repo, "--keep-corpus").returncode == 0
    tool = "build_aiask_graphify_corpus.py"
    published = evidence(repo) / "corpus"
    args = ["--workspace", str(repo), "--out"]
    assert child(repo, tool, *args, str(published), "--clean").returncode != 0
    scratch = evidence(repo).parent / "scratch/corpus"
    assert child(repo, tool, *args, str(scratch)).returncode == 0
    assert child(repo, tool, *args, str(scratch), "--clean").returncode == 0
    saved = scratch / "mine"
    saved.write_text("keep")
    assert child(repo, tool, *args, str(scratch), "--clean").returncode != 0
    assert saved.read_text() == "keep"


def test_local_definition_supersedes_an_earlier_reexport(repo):
    cli = repo / "packages/agent/src/aiask_agent/cli.py"
    cli.write_text("from other import add as main\ndef main(): return 3\n")
    git(repo, "commit", "-qam", "local definition after import")
    result = build(repo)
    assert result.returncode == 0, result.stderr
    affected = query(repo, action="affected", node="aiask_agent.cli.main:2", depth=1)
    assert "aiask" in {row["node"]["label"] for row in affected["data"]["nodes"]}

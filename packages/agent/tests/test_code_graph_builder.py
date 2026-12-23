"""Exercise the real builder and curator against a tiny offline workspace."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


BUILDER = Path(__file__).resolve().parents[3] / "scripts/code_graph/build_aiask_code_graph.py"


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "项目"
    root.mkdir()
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    (root / "graph.json").write_text('{"nodes": [], "links": []}', encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    return root


def build(workspace, *args):
    return subprocess.run(
        [sys.executable, "-B", str(BUILDER), "--workspace", str(workspace),
         "--graph", str(workspace / "graph.json"), *map(str, args)],
        cwd=workspace.parent, text=True, capture_output=True, timeout=15,
    )


@pytest.mark.parametrize("keep", [False, True])
def test_generated_corpus_cleanup_preserves_every_report(workspace, keep):
    process = build(workspace, *(["--keep-corpus"] if keep else []))
    assert process.returncode == 0, process.stderr
    (summary_path,) = (workspace / "reports/code-graph").glob("*/RUN_SUMMARY.json")
    summary = json.loads(summary_path.read_text())
    assert summary["counts"]["original"] == {"nodes": 0, "edges": 0}
    for field in ("curated_summary", "curated_report", "endpoint_map"):
        assert Path(summary[field]).is_file()
    corpus = Path(summary["corpus"])
    assert corpus.is_relative_to(workspace)
    assert corpus.exists() is keep
    if keep:
        assert (corpus / "pytest.ini").read_text() == "[pytest]\n"
    else:
        assert summary["corpus_removed"] is True


@pytest.mark.parametrize("clean", [False, True])
def test_supplied_corpus_is_never_overwritten_or_cleaned(workspace, clean):
    corpus = workspace / "reports/user-corpus"
    corpus.mkdir(parents=True)
    saved = corpus / "pytest.ini"
    saved.write_bytes(b"original contents")
    process = build(workspace, "--corpus", corpus, *(["--clean"] if clean else []))
    assert process.returncode == 0, process.stderr
    assert saved.read_bytes() == b"original contents"
    assert list(corpus.iterdir()) == [saved]
    assert list((workspace / "reports/code-graph").glob("*/curated/core.graph.json"))


def test_clean_rejects_a_run_containing_the_supplied_corpus(workspace):
    run = workspace / "reports/code-graph/previous"
    corpus = run / "my-input"
    corpus.mkdir(parents=True)
    saved = corpus / "keep.txt"
    saved.write_bytes(b"original")
    process = build(workspace, "--corpus", corpus, "--out", run, "--clean")
    assert process.returncode != 0
    assert saved.read_bytes() == b"original"


@pytest.mark.parametrize("flag", ["--out", "--corpus"])
def test_builder_rejects_output_through_project_escaping_symlink(workspace, flag):
    destination = workspace.parent / "sibling"
    destination.mkdir()
    link = workspace / "alias"
    link.symlink_to(destination, target_is_directory=True)
    process = build(workspace, flag, link / "other-project", "--keep-corpus")
    assert process.returncode != 0
    assert not list(destination.iterdir())


def test_implicit_cleanup_does_not_destroy_an_existing_corpus(workspace):
    run = workspace / "reports/code-graph/previous"
    corpus = run / "corpus"
    corpus.mkdir(parents=True)
    saved = corpus / "keep.txt"
    saved.write_bytes(b"original")
    process = build(workspace, "--out", run)
    assert saved.read_bytes() == b"original"
    assert process.returncode != 0


def test_clean_rejects_deleting_the_graph_input(workspace):
    run = workspace / "reports/code-graph/previous"
    run.mkdir(parents=True)
    source = run / "existing.json"
    source.write_bytes(b'{"nodes": [], "links": []}')
    process = build(workspace, "--out", run, "--clean", "--graph", source)
    assert process.returncode != 0
    assert source.is_file()


def test_graph_build_ignores_runtime_and_database_of_another_project(workspace, monkeypatch):
    foreign_runtime = workspace.parent / "other-project" / "runtime"
    monkeypatch.setenv("AIASK_RUNTIME_HOME", str(foreign_runtime))
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(foreign_runtime / "state.sqlite3"))
    process = build(workspace)
    assert process.returncode == 0, process.stderr
    assert (workspace / ".aiask-local/tmp").is_dir()
    assert not foreign_runtime.parent.exists()


@pytest.mark.parametrize("directory", ["tmp", "cache", "cache/uv"])
def test_graph_child_rejects_project_escaping_temp_or_cache(workspace, directory):
    foreign = workspace.parent / "foreign"
    foreign.mkdir()
    link = workspace / ".aiask-local" / directory
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(foreign, target_is_directory=True)
    process = build(workspace)
    assert process.returncode != 0
    assert "AIASK project" in process.stderr
    assert not list(foreign.iterdir())

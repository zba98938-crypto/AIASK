"""Read the checked-out source identity without importing application modules."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess


def git_output(checkout: Path, *args: str) -> str:
    """Use the selected checkout, including its own index, even under Git hooks."""
    env = {key: value for key, value in os.environ.items() if key not in {
        "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    }}
    return subprocess.check_output(
        ["git", "--no-optional-locks", *args], cwd=checkout, env=env,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", timeout=30,
    ).rstrip("\n")


def clean_revision(checkout: Path) -> dict[str, str]:
    """Refuse a subdirectory, dirty checkout, or an unstable HEAD."""
    checkout = checkout.resolve()
    if not (checkout / ".git").exists() or Path(git_output(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout:
        raise ValueError("A Git checkout root is required")
    revision, tree = git_output(checkout, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    if git_output(checkout, "status", "--porcelain=v1", "--untracked-files=normal"):
        raise ValueError("The checkout has uncommitted changes")
    if revision != git_output(checkout, "rev-parse", "HEAD"):
        raise ValueError("The checkout revision changed")
    return {"revision": revision, "tree": tree, "source_state": "clean"}


def graph_storage(checkout: Path) -> Path:
    """Only a verified linked checkout may share its outer repository's evidence."""
    project = checkout.resolve()
    if project.parent.name == ".worktrees" and (project.parent.parent / ".git").is_dir():
        outer = project.parent.parent
        common = Path(git_output(project, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        if common.resolve() != outer / ".git":
            raise ValueError("This checkout does not belong to the outer project")
        project = outer
    storage = project / ".aiask-local/evidence/code-graph"
    if storage.resolve() != storage:
        raise ValueError("A linked path cannot hold the current code graph")
    return storage

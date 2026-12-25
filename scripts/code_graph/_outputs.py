"""Constrain graph helpers to staging or separate scratch space."""

from pathlib import Path

from _integration_paths import project_directory, project_path


def output_directory(value: str | Path, *, clean_corpus: bool = False) -> Path:
    """Only the top-level publisher owns versioned directories and imports."""
    storage = project_directory() / ".aiask-local/evidence/code-graph"
    target = Path(value).expanduser()
    if not target.is_absolute():
        target = project_directory() / target
    checked = project_path(target, name="--out")
    if checked != target or not checked.is_relative_to(storage):
        raise ValueError("Use a direct path in the project's code-graph scratch directory")
    parts = checked.relative_to(storage).parts
    if parts[:1] == ("imports",):
        parts = parts[1:]
    staged = len(parts) == 3 and parts[0].startswith(".build-") and parts[1] == "run"
    scratch = checked.is_relative_to(storage / "scratch") and checked != storage / "scratch"
    if not scratch and not staged:
        raise ValueError("Only the builder can publish a code graph")
    if checked.exists() and any(checked.iterdir()) and not (scratch and clean_corpus):
        raise ValueError(f"Refusing to overwrite existing files: {checked}")
    return checked

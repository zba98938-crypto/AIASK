"""Check source discovery. scripts/testing/check_skill_artifacts.py verifies built archives."""

from __future__ import annotations

import hashlib
from pathlib import Path

import json

from aiask_skills import PROTOCOL_VERSION, bundle_path, discover, skill_paths


# The build hook copies these files into each release artifact.
CANONICAL_TREE = Path(__file__).resolve().parents[3] / "skills" / "finance"


def _skill_dirs(root: Path) -> set[str]:
    """Names of the skill directories under a tree, keyed by their SKILL.md."""
    return {path.parent.name for path in root.glob("*/SKILL.md")}


def _digests(root: Path) -> dict[str, str]:
    """Map each skill file's relative path to its content hash, ignoring build noise.

    Only walks directories that hold a SKILL.md, so the bundle's packaging
    ``__init__.py`` is not mistaken for missing content on the canonical side.
    """
    digests: dict[str, str] = {}
    for name in _skill_dirs(root):
        for path in sorted((root / name).rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            digests[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def test_bundle_contains_versioned_host_neutral_skills() -> None:
    paths = skill_paths()
    assert len(paths) >= 19
    assert bundle_path().is_dir()
    records = discover()
    assert len(records) == len(paths)
    assert all(item["protocol_version"] == PROTOCOL_VERSION for item in records)
    assert all(item["name"] for item in records)
    assert any(isinstance(item["capabilities"], list) and item["capabilities"] for item in records)


def test_discovered_names_are_unique_and_match_the_canonical_directories() -> None:
    names = [record["name"] for record in discover()]
    assert len(set(names)) == len(names)
    assert set(names) == _skill_dirs(CANONICAL_TREE)


def test_source_has_one_owner_and_installed_bundle_verifies_every_file() -> None:
    import aiask_skills

    bundled = Path(aiask_skills.__file__).resolve().parent / "bundle"
    if (bundled / "manifest.sha256.json").is_file():
        assert bundle_path() == bundled
        digests = json.loads((bundled / "manifest.sha256.json").read_bytes())
        assert _digests(bundled) == digests == _digests(CANONICAL_TREE)
    else:
        assert bundle_path() == CANONICAL_TREE
        assert not _skill_dirs(bundled)
        assert all((path.parent / "agents/openai.yaml").is_file() for path in skill_paths())

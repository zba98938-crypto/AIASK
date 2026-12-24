"""Ship canonical skills without creating generated files in the checkout."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

MANIFEST = "manifest.sha256.json"
BUNDLE = Path("src/aiask_skills/bundle")


def skill_files(root: Path) -> dict[str, Path]:
    resources = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"skill_resource_symlink: {relative}")
        if not path.is_file() or relative.as_posix() in ("__init__.py", MANIFEST):
            continue
        if len(relative.parts) < 2 or not (root / relative.parts[0] / "SKILL.md").is_file():
            raise ValueError(f"skill_descriptor_missing: {relative}")
        resources[relative.as_posix()] = path
    if not resources:
        raise ValueError(f"skill_resources_missing: {root}")
    return resources


class SkillBundleHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root).resolve()
        packaged = root / BUNDLE
        manifest = packaged / MANIFEST
        # An extracted sdist is complete and must validate against its own
        # manifest, even if it happens to be inside another checkout.
        source = packaged if manifest.is_file() else root.parent.parent / "skills/finance"
        resources = skill_files(source)
        digests = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in resources.items()}
        if manifest.is_file():
            if json.loads(manifest.read_bytes()) != digests:
                raise ValueError("skill_manifest_mismatch")
            return

        self._scratch = TemporaryDirectory(prefix="aiask-skill-build-")
        generated = Path(self._scratch.name) / MANIFEST
        generated.write_text(json.dumps(digests, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        destination = BUNDLE if self.target_name == "sdist" else Path("aiask_skills/bundle")
        for name, path in {**resources, MANIFEST: generated}.items():
            build_data["force_include"][str(path)] = (destination / name).as_posix()

    def finalize(self, version, build_data, artifact_path):
        if hasattr(self, "_scratch"):
            self._scratch.cleanup()

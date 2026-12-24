"""Test-support helpers shared by every AIASK package's test suite.

Nothing here is imported by production code paths.
"""

from pathlib import Path


def checkout_root(anchor: str | Path) -> Path:
    """Find the test's own checkout, not the process cwd or an installed package."""
    for parent in Path(anchor).resolve().parents:
        if (parent / "pyproject.toml").is_file() and (parent / "scripts/_integration_paths.py").is_file():
            return parent
    raise FileNotFoundError(f"No AIASK checkout containing {anchor}")

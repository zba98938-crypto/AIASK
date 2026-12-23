"""The optional cache writer must not touch a shared installation."""

from __future__ import annotations

import sys

import pytest


def test_eastmoney_rejects_cache_outside_project_before_import(tmp_path, monkeypatch):
    from aiask_finance_mcp.eastmoney import server

    root = tmp_path / "project"
    package = root / "deps/efinance"
    package.mkdir(parents=True)
    marker = tmp_path / "provider-imported"
    (package / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(package.parent))
    monkeypatch.delitem(sys.modules, "efinance", raising=False)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    (package / "data").symlink_to(tmp_path, target_is_directory=True)
    try:
        with pytest.raises(RuntimeError, match="project"):
            server._import_efinance()
        assert not marker.exists()
        (package / "data").unlink()
        ef = server._import_efinance()
        assert ef.__name__ == "efinance"
        assert marker.is_file()
    finally:
        sys.modules.pop("efinance", None)

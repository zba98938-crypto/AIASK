"""Shared process setup. Importing a runner does not configure its host."""

from __future__ import annotations

import logging
import os
import sys
from importlib import import_module
from pathlib import Path

from aiask_quant_core.runtime_paths import resolve_sqlite_path, runtime_path

from ..runtime_bootstrap import require_runtime

logger = logging.getLogger(__name__)


def project_root() -> Path:
    """A development root is optional for installed commands."""
    return Path(os.getenv("AIASK_PROJECT_ROOT") or Path.cwd()).expanduser().resolve()


def project_env_file() -> Path | None:
    if not os.getenv("AIASK_PROJECT_ROOT") or "aiask_hermetic_test_session" in sys.modules:
        return None
    if os.getenv("AIASK_LOAD_PROJECT_ENV", "").strip().lower() in {"0", "false", "no", "off"}:
        return None
    path = project_root() / ".env"
    return path if path.is_file() else None


def ensure_runtime_dirs() -> None:
    for relative in ("data/db", "logs", "tmp", "cache"):
        runtime_path(relative).mkdir(parents=True, exist_ok=True, mode=0o700)


def configure_stdio_utf8() -> None:
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleCP(65001)
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except (AttributeError, OSError) as exc:
            logger.warning("Cannot set Windows console code page: %s", exc)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError) as exc:
                logger.warning("Cannot configure UTF-8 output: %s", exc)


def load_provider_env(*, override: bool = False) -> dict:
    """Use the first installed data provider with an environment loader."""
    for distribution, module in (("akshare-mcp", "akshare_mcp"), ("data-mcp", "aiask_data_mcp")):
        try:
            provider = import_module(f"{module}.env_loader")
        except ImportError:
            continue
        loader = getattr(provider, "load_mcp_env", None) or getattr(provider, "load_env", None)
        if callable(loader):
            try:
                loader(override=override)
            except Exception as exc:
                logger.warning("Environment load via %s failed: %s", module, exc)
                continue
            return {"loaded": True, "provider": distribution, "module": module}
    return {"loaded": False, "provider": None, "reason": "no_data_provider_installed"}


def bootstrap_runtime() -> None:
    require_runtime()
    sqlite_path = str(resolve_sqlite_path())
    os.environ.setdefault("AIASK_SQLITE_PATH", sqlite_path)
    os.environ.setdefault("AKSHARE_MCP_SQLITE_PATH", sqlite_path)


def configure_logging() -> None:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s %(filename)s:%(lineno)d: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

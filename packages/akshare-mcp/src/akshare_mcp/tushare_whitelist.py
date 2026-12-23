import json
import os
from pathlib import Path
from typing import Any, Optional

from aiask_quant_core.runtime_paths import project_path, runtime_path


def configured_whitelist_path(value: str | None = None) -> Path:
    """Use the same output path for the scanner and the running provider."""
    configured = (value or os.getenv("TUSHARE_WHITELIST_PATH", "")).strip()
    if configured:
        return project_path(configured, name="TUSHARE_WHITELIST_PATH")
    return runtime_path("config", "tushare_proxy_whitelist.json")


def _default_whitelist_path() -> Path:
    # Explicit absolute inputs are read-only. The scanner checks writes separately.
    configured = os.getenv("TUSHARE_WHITELIST_PATH", "").strip()
    if configured and Path(configured).expanduser().is_absolute():
        return Path(configured).expanduser()
    local = configured_whitelist_path()
    if configured or local.is_file():
        return local
    return Path(__file__).resolve().parent / "config" / "tushare_proxy_whitelist.json"


def load_tushare_whitelist(path: Optional[str] = None) -> dict[str, Any]:
    target = Path(path).expanduser() if path else _default_whitelist_path()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def is_api_supported(api_name: str, path: Optional[str] = None) -> Optional[bool]:
    payload = load_tushare_whitelist(path)
    supported = payload.get("supported") if isinstance(payload, dict) else None
    if not supported:
        return None
    return api_name in supported

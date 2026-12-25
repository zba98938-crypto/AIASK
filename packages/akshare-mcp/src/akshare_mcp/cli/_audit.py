"""Command-line configuration for market-data audits."""
import logging
import os
import sys


def configure_logging() -> None:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            configure = getattr(stream, "reconfigure", None)
            if configure:
                try:
                    configure(encoding="utf-8", errors="replace")
                except (ValueError, OSError) as exc:
                    logging.warning("Cannot configure UTF-8 output: %s", exc)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(levelname)s] %(name)s %(filename)s:%(lineno)d: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

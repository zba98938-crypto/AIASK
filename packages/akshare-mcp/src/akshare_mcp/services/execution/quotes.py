"""Lazy executor shared by quote enrichment and service shutdown."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

_REALTIME_QUOTE_SKIP_UNTIL: dict[str, float] = {}
_REALTIME_QUOTE_EXECUTOR: ThreadPoolExecutor | None = None
_REALTIME_QUOTE_EXECUTOR_LOCK = Lock()



def get_realtime_quote_executor() -> ThreadPoolExecutor:
    global _REALTIME_QUOTE_EXECUTOR
    with _REALTIME_QUOTE_EXECUTOR_LOCK:
        if _REALTIME_QUOTE_EXECUTOR is None:
            _REALTIME_QUOTE_EXECUTOR = ThreadPoolExecutor(
                max_workers=max(1, int(os.getenv("EXECUTION_MANAGER_REALTIME_ENRICH_MAX_WORKERS", "4") or "4")),
                thread_name_prefix="execution-realtime",
            )
        return _REALTIME_QUOTE_EXECUTOR


def shutdown_realtime_quote_executor(*, wait: bool = False) -> None:
    global _REALTIME_QUOTE_EXECUTOR
    with _REALTIME_QUOTE_EXECUTOR_LOCK:
        executor = _REALTIME_QUOTE_EXECUTOR
        _REALTIME_QUOTE_EXECUTOR = None
    _REALTIME_QUOTE_SKIP_UNTIL.clear()
    if executor is not None:
        executor.shutdown(wait=wait, cancel_futures=True)

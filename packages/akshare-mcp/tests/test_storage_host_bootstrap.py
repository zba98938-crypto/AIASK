"""Real host switches in fresh processes. Adapters are never connected."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from aiask_quant_core.storage import runtime_hooks as storage
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from aiask_quant_core.testing import checkout_root
from akshare_mcp.adapters import strategy_factory_runtime as akshare
from strategy_factory.api.runner_commands import runner_environment
from strategy_factory.api.runtime import get_db_provider
from strategy_factory.runtime.default_bootstrap import (
    DEFAULT_RUNTIME_PROVIDER_CONFIGURATOR as AKSHARE,
    STANDALONE_RUNTIME_PROVIDER_CONFIGURATOR as STANDALONE,
    ensure_default_runtime_services as ensure,
)
from strategy_factory.runtime.standalone_providers import configure_standalone_runtime_services


def _external_classifier(text):
    return "external"


def _external_close():
    pass


def _visible_bindings():
    return get_db_provider(), SQLiteAdapter(":memory:").storage_context, storage.iter_cleanup_callbacks()


def _check_failure(case):
    ensure(configurator_path=STANDALONE)
    before = _visible_bindings()
    if case == "missing":
        with pytest.raises(RuntimeError, match="missing_after_configuration"):
            ensure(configurator_path=AKSHARE, required_providers=("db_provider", "missing_after_configuration"))
    elif case == "partial":
        def partial_host():
            akshare.configure_strategy_factory_runtime_services()
            with ThreadPoolExecutor(max_workers=1) as readers:
                assert readers.submit(_visible_bindings).result(timeout=10) == before
            raise RuntimeError("late failure")

        with patch.object(akshare, "partial_host", partial_host, create=True):
            with pytest.raises(RuntimeError, match="late failure"):
                ensure(configurator_path=AKSHARE.split(":")[0] + ":partial_host")
    else:
        with patch.object(akshare, "build_strategy_factory_providers", side_effect=RuntimeError("build failed")):
            with pytest.raises(RuntimeError, match="build failed"):
                if case == "direct_failure":
                    akshare.configure_strategy_factory_runtime_services()
                else:
                    ensure(configurator_path=AKSHARE)
    assert _visible_bindings() == before
    assert storage.get_text_embedding_service_factory() is None


def _check_switch(direct):
    from akshare_mcp.services import close_shared_runtime_clients
    from akshare_mcp.services.event_extraction import extract_events

    def select(path):
        if not direct:
            ensure(configurator_path=path)
        elif path == STANDALONE:
            configure_standalone_runtime_services()
        else:
            akshare.configure_strategy_factory_runtime_services()

    select(STANDALONE)
    original = SQLiteAdapter(":memory:")
    select(AKSHARE)
    hosted = SQLiteAdapter(":memory:")
    assert hosted.storage_context.event_extractor is extract_events
    assert hosted.storage_context.headline_sentiment_classifier is not _external_classifier
    assert callable(storage.get_text_embedding_service_factory())
    select(STANDALONE)
    current = SQLiteAdapter(":memory:")
    assert current.storage_context == original.storage_context
    assert current.storage_context.event_extractor is None
    assert current.storage_context.headline_sentiment_classifier is _external_classifier
    assert hosted.storage_context.event_extractor is extract_events
    assert storage.get_text_embedding_service_factory() is None
    assert storage.iter_cleanup_callbacks() == (_external_close, close_shared_runtime_clients)
    select(AKSHARE)
    assert storage.iter_cleanup_callbacks() == (_external_close, close_shared_runtime_clients)


@pytest.mark.parametrize("case", ["construction", "missing", "partial", "switch", "direct_failure", "direct_switch"])
def test_host_configuration_isolates_new_storage_bindings(tmp_path, monkeypatch, case):
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(checkout_root(__file__)))
    monkeypatch.delenv("AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR", raising=False)
    result = subprocess.run(
        [sys.executable, "-B", os.path.abspath(__file__), case],
        env=runner_environment(), cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


if __name__ == "__main__":
    storage.configure_storage_runtime_hooks(
        headline_sentiment_classifier=_external_classifier, cleanup_callbacks=(_external_close,),
    )
    if sys.argv[1].endswith("switch"):
        _check_switch(direct=sys.argv[1] == "direct_switch")
    else:
        _check_failure(sys.argv[1])

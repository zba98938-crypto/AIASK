"""The quality session must not arm paper-execution compensation by default.

Compensation backfills paper orders/trades/positions, so a session that turns it
on is no longer an observation run — its evidence is partly manufactured. The
guard is exercised directly through the installed session entry point.
"""

from __future__ import annotations

import argparse
import os

import pytest


_COMPENSATION_ENV_KEYS = (
    "INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_ENABLED",
    "INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_BATCH_LIMIT",
    "INCUBATION_FACTORY_EXECUTION_AUDIT_NATIVE_EVIDENCE_BACKFILL_ENABLED",
    "INCUBATION_FACTORY_EXECUTION_AUDIT_NATIVE_EVIDENCE_BACKFILL_BATCH_LIMIT",
    "INCUBATION_FACTORY_STALE_PAPER_POSITION_CLOSURE_ENABLED",
    "INCUBATION_FACTORY_STALE_PAPER_POSITION_CLOSURE_BATCH_LIMIT",
)

from strategy_factory.cli.run_strategy_factory_quality_session import (
    _apply_compensation_logic_if_enabled,
)


@pytest.fixture
def clean_compensation_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _COMPENSATION_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize("flag", [None, False, 0, ""])
@pytest.mark.parametrize("inherited", [None, "1"])
def test_verification_disables_repairs(clean_compensation_env, monkeypatch, flag, inherited):
    for key in _COMPENSATION_ENV_KEYS:
        if inherited:
            monkeypatch.setenv(key, inherited)
    _apply_compensation_logic_if_enabled(argparse.Namespace(enable_compensation=flag))
    for key in _COMPENSATION_ENV_KEYS:
        if key.endswith("_ENABLED"):
            assert os.environ[key] == "0"
        else:
            assert os.environ.get(key) == inherited


@pytest.mark.parametrize("flag", [True, "false", "1"])
def test_quality_session_rejects_repair_requests(clean_compensation_env, flag):
    with pytest.raises(ValueError, match="quality_session_compensation_forbidden"):
        _apply_compensation_logic_if_enabled(argparse.Namespace(enable_compensation=flag))
    assert all(key not in os.environ for key in _COMPENSATION_ENV_KEYS)

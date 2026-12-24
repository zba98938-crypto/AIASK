"""The quality session must not arm paper-execution compensation by default.

Compensation backfills paper orders/trades/positions, so a session that turns it
on is no longer an observation run — its evidence is partly manufactured. The
guard is exercised directly through the installed session entry point.
"""

from __future__ import annotations

import argparse
import ast
import logging
import os
from pathlib import Path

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
    LOGGER, _apply_compensation_logic_if_enabled,
)


@pytest.fixture
def clean_compensation_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _COMPENSATION_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_compensation_is_off_when_no_flag_is_given(clean_compensation_env) -> None:
    _apply_compensation_logic_if_enabled(argparse.Namespace())
    for key in _COMPENSATION_ENV_KEYS:
        assert os.environ.get(key) is None, f"{key} was armed without an explicit request"


def test_compensation_is_off_when_explicitly_disabled(clean_compensation_env) -> None:
    _apply_compensation_logic_if_enabled(argparse.Namespace(enable_compensation=False))
    for key in _COMPENSATION_ENV_KEYS:
        assert os.environ.get(key) is None, f"{key} was armed despite enable_compensation=False"


def test_compensation_is_armed_only_on_explicit_opt_in(clean_compensation_env) -> None:
    # The guard must not be so tight that the documented opt-in stops working.
    _apply_compensation_logic_if_enabled(argparse.Namespace(enable_compensation=True))
    assert os.environ["INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_ENABLED"] == "1"
    assert os.environ["INCUBATION_FACTORY_STALE_PAPER_POSITION_CLOSURE_ENABLED"] == "1"
    assert (
        os.environ["INCUBATION_FACTORY_EXECUTION_AUDIT_NATIVE_EVIDENCE_BACKFILL_ENABLED"] == "1"
    )


def test_opt_in_warns_that_this_is_not_an_observation_run(
    clean_compensation_env, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        _apply_compensation_logic_if_enabled(argparse.Namespace(enable_compensation=True))
    assert any(
        "NOT production observation mode" in record.getMessage() for record in caplog.records
    ), "arming compensation must say the run is no longer an observation run"


def test_a_falsy_non_bool_flag_does_not_arm_compensation(clean_compensation_env) -> None:
    for falsy in (0, "", None, [], "false"):
        for key in _COMPENSATION_ENV_KEYS:
            os.environ.pop(key, None)
        _apply_compensation_logic_if_enabled(argparse.Namespace(enable_compensation=falsy))
        armed = os.environ.get("INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_ENABLED")
        if falsy == "false":
            # A non-empty string is truthy in Python; record the real behaviour
            # so a future change to strict parsing is a deliberate decision.
            assert armed == "1"
        else:
            assert armed is None, f"compensation armed by falsy flag {falsy!r}"

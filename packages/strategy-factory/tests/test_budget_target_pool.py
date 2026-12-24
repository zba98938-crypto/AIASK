"""A budget key may be supplied explicitly or derived from tradable symbols."""

import pytest

from strategy_factory.application._budget_feedback import derive_target_pool_id


@pytest.mark.parametrize(("payload", "expected"), [
    ({}, None),
    ({"target_pool_id": "manual", "theme_code": "theme", "target_symbols": ["600519"]}, "manual"),
    ({"event_context": {"theme_code": "theme", "target_symbols": ["600519"]}}, "theme"),
    ({"event_context": {"target_symbols": ["600000"]}}, "symbols:600000"),
    ({"target_symbols": ["000001", "600519", "000001"]}, "symbols:000001,600519"),
    ({"research_task": {"target_symbols": ["000001", "600519"]}}, "symbols:000001,600519"),
    ({"stock_pool": {"selection_mode": "Pinned", "symbols": ["600519", "000001", "600519"]}},
     "pinned:600519,000001"),
])
def test_derive_budget_target_pool_id(payload, expected):
    assert derive_target_pool_id(payload) == expected

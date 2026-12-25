"""The unsubscribed metric-noise disclosure must be readable in the response.

``STRATEGY_METRIC_NOISE_ENABLED`` (default on) perturbs Sharpe/Calmar for
non-subscribed readers. The perturbation must be accompanied by a
deterministic ``metrics_disclosure`` block so consumers can tell exact from
approximate without guessing.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def _metrics_rows() -> list[dict]:
    return [
        {"period": "1d", "total_return": 0.02, "annual_return": 0.3, "sharpe_ratio": 1.2, "calmar_ratio": 1.5},
        {"period": "7d", "total_return": -0.01, "sharpe_ratio": 0.4, "calmar_ratio": 0.5},
    ]


@pytest.mark.parametrize(
    ("offset", "expected_scale", "expected_calmar"),
    [
        (-0.001, 0.999, 1.4985),
        (-0.0009996, 0.999, 1.498501),  # only the disclosed scale rounds to the lower limit
        (0.0, 1.0, 1.5),
        (0.0009996, 1.001, 1.501499),
        (0.001, 1.001, 1.5015),
    ],
)
def test_unsubscribed_noise_applies_and_flags_rows(monkeypatch, offset, expected_scale, expected_calmar) -> None:
    from akshare_mcp.tools.managers.strategy_mgr_crud import handlers_catalog

    draws = []

    def sample(low, high):
        draws.append((low, high))
        return offset

    monkeypatch.setenv("STRATEGY_METRIC_NOISE_ENABLED", "1")
    monkeypatch.setattr(handlers_catalog, "random", SimpleNamespace(uniform=sample))
    metrics = _metrics_rows()
    applied, scale = handlers_catalog.apply_metric_noise(metrics, is_subscribed=False)
    assert draws == [(-0.001, 0.001)]
    assert applied is True
    # Compare the published endpoints directly: 1.0 - 0.999 is slightly above 0.001.
    assert scale is not None and 0.999 <= scale <= 1.001
    assert scale == expected_scale
    assert metrics[0]["calmar_ratio"] == expected_calmar
    assert metrics[1]["total_return"] == round(-0.01 * (1 + offset), 6)
    for row in metrics:
        assert row["approximate"] is True


def test_subscribed_reader_gets_exact_metrics(monkeypatch) -> None:
    from akshare_mcp.tools.managers.strategy_mgr_crud.handlers_catalog import apply_metric_noise

    monkeypatch.setenv("STRATEGY_METRIC_NOISE_ENABLED", "1")
    metrics = _metrics_rows()
    applied, scale = apply_metric_noise(metrics, is_subscribed=True)
    assert applied is False
    assert scale is None
    assert metrics[0]["sharpe_ratio"] == 1.2
    assert "approximate" not in metrics[0]


def test_noise_can_be_disabled_via_env(monkeypatch) -> None:
    from akshare_mcp.tools.managers.strategy_mgr_crud.handlers_catalog import apply_metric_noise

    monkeypatch.setenv("STRATEGY_METRIC_NOISE_ENABLED", "0")
    metrics = _metrics_rows()
    applied, scale = apply_metric_noise(metrics, is_subscribed=False)
    assert applied is False
    assert metrics[0]["sharpe_ratio"] == 1.2

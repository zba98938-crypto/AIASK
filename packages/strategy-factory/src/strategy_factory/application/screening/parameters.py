"""Resolve missing strategy parameters and identify perturbation baselines."""

from __future__ import annotations

import logging
from typing import List

logger = logging.getLogger(__name__)


# ── 参数补充工具函数（Gate-2 使用） ──────────────────────────────────────
_TASK_META_KEYS = {
    "task_attempt_count", "task_stage_attempt_count", "candidate_local_attempt_count",
    "task_local_attempt_count", "candidate_local_selected_count", "task_local_selected_count",
    "task_network_request_count", "task_real_request_count", "task_compatibility_skip_count",
    "task_cooldown_skip_count", "task_compatibility_failure_count",
    "task_effective_response_count", "task_empty_200_response_count",
    "task_compatibility_failure_ratio", "task_effective_response_ratio",
    "task_selected_count",
}


def _ensure_strategy_params(strategy_type: str, params: dict, *, research_task: dict | None = None) -> dict:
    """确保 params 包含实际的策略参数，缺失时用 Spawner 默认值补充。

    PR-S21：如果传入了 research_task，且其中带有 stock_profile 驱动的
    ``param_search_space / profile_param_band``，优先用画像 band 的
    ``preferred`` 作为默认值，其次再用 spawner legacy default。
    这样在 candidate.params 为空（早期 LLM 失败、staged 流水线超时回退）时，
    BULK 路径仍能拿到画像差异化的默认参数，而不是统一回到 family 默认。
    """
    resolved = dict(params or {})
    strategy_params = {k: v for k, v in resolved.items() if k not in _TASK_META_KEYS}
    if not strategy_params:
        # PR-S21：先尝试从 task 的 param_search_space / profile_param_band 取 preferred
        band_params: dict = {}
        try:
            from ...domain.parameter_distribution_registry import (
                ParameterDistributionRegistry,
            )
            task = dict(research_task or {})
            band = task.get("param_search_space") or task.get("profile_param_band")
            band_sample = ParameterDistributionRegistry.sample_from_param_band(band, idx=0)
            if band_sample:
                band_params = dict(band_sample.get("params") or {})
        except Exception:
            band_params = {}

        try:
            from ...domain.spawner import StrategySpawner
            spawner = StrategySpawner.__new__(StrategySpawner)
            default_params = spawner._legacy_varied_defaults(str(strategy_type or "momentum"), 0, snapshot=None)
            merged_defaults = dict(default_params or {})
            if band_params:
                merged_defaults.update(band_params)
            if merged_defaults:
                resolved = {**merged_defaults, **resolved}
        except Exception:
            if band_params:
                resolved = {**band_params, **resolved}
    return resolved


class PerturbationInputs:
    @staticmethod
    def _per_code_baseline_metrics(primary_results: List[dict]) -> dict[str, dict]:
        """Index successful per-code backtest payloads by code.

        Each entry of ``primary_results`` is already the engine's ``data``
        payload (see ``_test_one``), so it is used as-is. Reading a nested
        ``data`` key here once yielded ``{}`` for every code, which made every
        perturbation study end with ``baseline_trades_unavailable``.
        """
        out: dict[str, dict] = {}
        for item in primary_results or []:
            if not isinstance(item, dict):
                continue
            code = item.get("code")
            if code:
                out.setdefault(str(code), dict(item))
        return out

    @staticmethod
    def _strategy_tunable_keys(strategy_type: str) -> frozenset[str]:
        """Numeric tunables the spawner defines for ``strategy_type``.

        Empty when the type has no spawner defaults; the study then reports
        ``no_numeric_params`` instead of perturbing metadata.
        """
        try:
            from ...domain.spawner import StrategySpawner

            spawner = StrategySpawner.__new__(StrategySpawner)
            defaults = spawner._legacy_varied_defaults(str(strategy_type or ""), 0, snapshot=None)
        except Exception:
            logger.debug("BacktestFilter: no spawner defaults for %s", strategy_type, exc_info=True)
            return frozenset()
        return frozenset(
            str(k)
            for k, v in dict(defaults or {}).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        )

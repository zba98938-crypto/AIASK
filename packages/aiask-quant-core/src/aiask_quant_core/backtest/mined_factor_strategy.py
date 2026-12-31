"""A research-only single-instrument rule using a verified, signed factor series."""
from __future__ import annotations

from copy import deepcopy

import numpy as np
import pandas as pd

from ..factor_expression import evaluate_compiled_factor
from ..factor_timing import STRATEGY, compile_timing_experiment
from .dsl_strategy import DslRuleStrategy
from .strategy_base import IStrategy
from .utils import normalize_trade_date


class MinedFactorTiming(IStrategy):
    """Trade a signed score above its preceding H-bar mean for at most H bars.

    This timing experiment is independent of the original cross-sectional IC test.
    Reuse the DSL position state machine so holdout warmup creates no positions.
    """

    @classmethod
    def name(cls):
        return STRATEGY

    @classmethod
    def description(cls):
        return "研究用单标的因子择时，需独立验证"

    def get_parameters(self):
        return deepcopy(self.params)

    def set_parameters(self, params):
        self.params = deepcopy(params)
        self.compiled = compile_timing_experiment(self.params)
        execution = self.params["factor_execution"]
        self.horizon = execution["horizon_days"]
        self.direction = execution["direction"]
        self.start = max(0, int(params.get("trade_start_index") or 0))
        self.position = DslRuleStrategy()
        self.position.set_parameters({"trade_start_index": self.start, "risk_rules": {"max_holding_days": self.horizon}})

    def factor_values(self, klines):
        days = [normalize_trade_date(r.get("date") or r.get("trade_date") or r.get("time")) for r in klines]
        if not all(days) or any(a >= b for a, b in zip(days, days[1:])):
            raise ValueError("factor_trade_dates_invalid")
        frame = pd.DataFrame(klines)
        sources = {"close"}
        for field in self.compiled["referenced_fields"]:
            if field in {"open", "high", "low", "amount", "volume"}:
                sources.add(field)
            if field == "volume_ratio_5_20":
                sources.add("volume")
        for name in sources:
            if name not in frame or not np.isfinite(pd.to_numeric(frame[name], errors="coerce")).all():
                raise ValueError(f"factor_input_unavailable:{name}")
        return self.direction * evaluate_compiled_factor(self.compiled, frame)

    def generate_signal_events_from_klines(self, klines):
        values = self.factor_values(klines)
        reference = values.shift(1).rolling(self.horizon, min_periods=self.horizon).mean()
        valid = np.isfinite(values) & np.isfinite(reference)
        if not valid.iloc[self.start:].any():
            raise ValueError("factor_score_unavailable")
        entry = (valid & (values > reference)).to_numpy(dtype=bool)
        exit_ = (~valid | (values <= reference)).to_numpy(dtype=bool)
        frame = pd.DataFrame(klines)
        for field in ("open", "high", "low"):
            if field not in frame:
                frame[field] = frame["close"]
        return self.position._build_signal_events(frame, entry, exit_)

    def generate_entry_exit_masks_from_klines(self, klines):
        signals = np.zeros(len(klines), dtype=np.int8)
        for event in self.generate_signal_events_from_klines(klines):
            signals[event["index"]] = event["signal"]
        return signals == 1, signals == -1

    def generate_signals(self, closes, volumes=None):
        # Price-only fallbacks can manufacture missing OHLCV fields. Fail closed.
        raise ValueError("factor_dated_klines_required")

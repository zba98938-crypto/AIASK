"""Bind registered defaults at public construction time for older integrations."""
from __future__ import annotations

from functools import wraps

from ..application.collect import DataCollector as _Collector
from ..application.factory_scheduler import StrategyFactoryScheduler as _Scheduler
from ..application.submitter import StrategySubmitter as _Submitter
from ..runtime.composition import compatibility_providers, legacy_scheduler_dependencies


class DataCollector(_Collector):
    def __init__(self, *, sentiment_analyzer_factory=None, index_kline_provider=None, providers=None):
        host = providers if providers is not None else compatibility_providers()
        sentiment = host.sentiment_analyzer
        if sentiment_analyzer_factory is None and sentiment is not None:
            def sentiment_analyzer_factory():
                return sentiment

        super().__init__(
            sentiment_analyzer_factory=sentiment_analyzer_factory,
            index_kline_provider=index_kline_provider if index_kline_provider is not None else host.index_kline_provider,
        )


class StrategySubmitter(_Submitter):
    def __init__(self, *, validation_gateway=None, risk_gateway=None, incubation_gateway=None,
                 factor_pool_gateway=None, providers=None):
        super().__init__(
            providers=providers if providers is not None else compatibility_providers(),
            validation_gateway=validation_gateway,
            risk_gateway=risk_gateway,
            incubation_gateway=incubation_gateway,
            factor_pool_gateway=factor_pool_gateway,
        )


class StrategyFactoryScheduler(_Scheduler):
    """A direct constructor takes its own snapshot, independent of the shared getter."""

    @wraps(_Scheduler.__init__)
    def __init__(self, *args, **kwargs):
        if kwargs.get("dependencies") is None:
            kwargs["dependencies"] = legacy_scheduler_dependencies(kwargs, shared=False)
        super().__init__(*args, **kwargs)

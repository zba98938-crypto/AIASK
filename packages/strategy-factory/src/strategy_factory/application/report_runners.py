"""Late binding of local report evaluators keeps optional backtest imports lazy."""
async def _run_validation_report(*args, **kwargs):
    from .panels import _run_validation_report as target

    return await target(*args, **kwargs)


async def run_validation_report(*args, **kwargs):
    return await _run_validation_report(*args, **kwargs)


async def _run_risk_report(*args, **kwargs):
    from .panels import _run_risk_report as target

    return await target(*args, **kwargs)


async def run_risk_report(*args, **kwargs):
    return await _run_risk_report(*args, **kwargs)

"""Direct access to the host-independent quant-core calculation implementations."""
from types import SimpleNamespace

from aiask_quant_core.backtest import BacktestEngine, StrategyRegistry
from aiask_quant_core.data_pipeline import normalize_klines


def get_backtest_engine_class():
    return BacktestEngine


def get_strategy_registry():
    return StrategyRegistry


def get_normalize_klines():
    return normalize_klines


def get_risk_model_class():
    from aiask_quant_core.risk_model import RiskModel

    return RiskModel


def get_validation_runtime():
    import aiask_quant_core.validation as validation_runtime

    return SimpleNamespace(
        FactorValidationPipeline=validation_runtime.FactorValidationPipeline,
        PurgedKFoldCV=validation_runtime.PurgedKFoldCV,
        WalkForwardValidator=validation_runtime.WalkForwardValidator,
        bootstrap_ic_ci=validation_runtime.bootstrap_ic_ci,
        deflated_sharpe_ratio=validation_runtime.deflated_sharpe_ratio,
        probability_of_backtest_overfitting=validation_runtime.probability_of_backtest_overfitting,
        white_reality_check=validation_runtime.white_reality_check,
        hansen_spa_test=validation_runtime.hansen_spa_test,
    )

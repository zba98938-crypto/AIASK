"""Adapters from legacy host supports to Strategy Factory provider protocols.

The application layer only consumes public provider methods.  Older hosts
still expose the pre-migration private support surface; these adapters contain
that compatibility in one runtime-boundary module.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..contracts.dependencies import RuntimeProviders, require_provider
from .composition import compatibility_providers


class LegacyIncubationProvider:
    """Compatibility boundary for hosts that only expose the original private methods."""

    def __init__(self, support: Any):
        from ..application.incubation.predictions import IncubationPredictionService

        self.support = support
        self.predictions = IncubationPredictionService()

    @property
    def dry_run(self) -> bool:
        return bool(getattr(self.support, "dry_run", False))

    @property
    def run_time(self):
        return getattr(self.support, "run_time", None)

    async def start_paper_runtime(self) -> None:
        start = getattr(self.support, "_start_paper_trading_daemons", None)
        if callable(start) and not self.dry_run:
            await start()

    async def stop_paper_runtime(self) -> None:
        stop = getattr(self.support, "_stop_paper_trading_daemons", None)
        if callable(stop) and not self.dry_run:
            await stop()

    _start_paper_trading_daemons = start_paper_runtime
    _stop_paper_trading_daemons = stop_paper_runtime

    async def get_db(self) -> Any:
        """Public name required by ``IncubationRuntimeSupport``."""
        public = getattr(self.support, "get_db", None)
        if callable(public):
            return await public()
        return await self.support._get_db()

    # Retained so hosts and tests that still call the underscored name keep
    # working; both route through the same resolution.
    async def _get_db(self) -> Any:
        return await self.get_db()

    async def scan_and_accept_strategies(self, db: Any) -> dict[str, Any]:
        from ..application.incubation.provider import summarize_intake

        return summarize_intake(await self.support._intake.scan_and_accept(db))

    async def run_recompile_remediation(self, db: Any) -> dict[str, Any]:
        return await self.support._run_recompile_remediation(db) or {}

    async def list_incubating_strategies(self, db: Any, limit: int = 100) -> list[dict[str, Any]]:
        del limit
        return await self.support._list_incubating(db)

    async def list_paper_observation_strategies(self, db: Any, limit: int = 100) -> list[dict[str, Any]]:
        del limit
        return await self.support._list_paper_observation(db)

    async def list_diagnostic_observation_strategies(self, db: Any, limit: int = 50) -> list[dict[str, Any]]:
        del limit
        return await self.support._list_diagnostic_observation(db)

    async def generate_signals(self, db: Any, strategy: dict[str, Any]) -> dict[str, Any]:
        return await self.support._signal_generator.generate(db, strategy)

    async def settle_strategy_orders(
        self, db: Any, strategy: dict[str, Any], signal_result: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self.support._settle_strategy_orders(
            db, strategy, signal_result=signal_result
        )
        if result is None:
            raise RuntimeError("settlement_result_missing")
        return dict(result)

    async def cleanup_rejected_positions(self, db: Any) -> dict[str, Any]:
        method = getattr(self.support, "_run_rejected_strategy_position_cleanup", None)
        return await method(db) if callable(method) else {"status": "skipped", "reason": "unsupported"}

    async def close_stale_paper_positions(self, db: Any, strategies: list[dict[str, Any]]) -> dict[str, Any]:
        method = getattr(self.support, "_run_stale_paper_position_closure", None)
        return await method(db, strategies=strategies) if callable(method) else {"status": "skipped", "reason": "unsupported"}

    async def run_execution_audit_acceptance(self, db: Any, strategies: list[dict[str, Any]]) -> dict[str, Any]:
        method = getattr(self.support, "_run_execution_audit_acceptance", None)
        return await method(db, strategies=strategies) if callable(method) else {"status": "skipped", "reason": "unsupported"}

    async def verify_forward_returns(self, db: Any, strategy: dict[str, Any]) -> dict[str, Any]:
        return await self.support._forward_verifier.verify(db, strategy)

    async def record_metrics(
        self, db: Any, strategy: dict[str, Any], verification: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self.support._metrics_recorder.record(db, strategy, verification)
        if result is None:
            raise RuntimeError("incubation_metric_write_failed: no saved record")
        return dict(result or {})

    async def verify_trade_predictions(self, db: Any) -> dict[str, Any]:
        verifier = self.support._trade_prediction_verifier
        method = getattr(verifier, "verify_pending", None) or getattr(verifier, "verify", None)
        if not callable(method):
            raise RuntimeError("verifier_method_missing")
        return await method(db)

    async def write_daily_predictions(
        self, db: Any, strategy: dict[str, Any], signal_result: dict[str, Any],
    ) -> dict[str, Any]:
        return await self.predictions.write_daily_predictions(db, strategy, signal_result)

    # Horizon scoring and calibration are implemented by the host (akshare-mcp
    # owns HorizonScorer / CalibrationService); strategy-factory must not import
    # it.  Delegate to the host support and say so when it lacks the hook.
    async def score_horizon_predictions(self, db: Any) -> dict[str, Any]:
        hook = getattr(self.support, "score_horizon_predictions", None)
        if not callable(hook):
            return {"status": "degraded", "reason": "score_horizon_predictions_unavailable"}
        return await hook(db)

    async def run_calibration(self, db: Any) -> dict[str, Any]:
        hook = getattr(self.support, "run_calibration", None)
        if not callable(hook):
            return {"status": "degraded", "reason": "run_calibration_unavailable"}
        return await hook(db)

    async def evaluate_selective_gate(self, db: Any, *, signal_date: date | datetime | str) -> dict[str, Any]:
        return await self.predictions.evaluate_selective_gate(db, signal_date=signal_date)

    async def get_read_only_db(self) -> Any:
        readonly = getattr(self.support, "get_read_only_db", None) or getattr(self.support, "_get_read_only_db", None)
        if not callable(readonly):
            raise RuntimeError("dry_run_requires_read_only_database_provider")
        return await readonly()

    async def run_pipeline(self, db: Any, strategies: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.support._run_pipeline(db, strategies=strategies)

    async def generate_hit_rate_report(
        self, db: Any, strategies: list[dict[str, Any]],
        verifications: dict[str, dict[str, Any]], pipeline_result: dict[str, Any],
        *, trade_prediction_result: dict[str, Any], report_date: Any = None, persist: bool = True,
    ) -> dict[str, Any]:
        return await self.support._reporter.generate(
            db, strategies, verifications, pipeline_result,
            trade_prediction_result=trade_prediction_result, report_date=report_date, persist=persist,
        )

    async def write_feedback(self, db: Any, report: dict[str, Any]) -> dict[str, Any]:
        return await self.support._feedback_writer.write(db, report)

    async def run_accelerator(
        self, db: Any, strategies: list[dict[str, Any]],
        verifications: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        return await self.support._accelerator.evaluate_batch(db, strategies, verifications)

    async def monitor_alerts(self, db: Any) -> dict[str, Any]:
        monitor = self.support._alert_monitor
        method = getattr(monitor, "check", None) or getattr(monitor, "monitor", None)
        if not callable(method):
            raise RuntimeError("alert_monitor_method_missing")
        return await method(db)


class LegacyFactorMiningProvider:
    def __init__(self, support: Any):
        self.support = support

    async def get_db(self) -> Any:
        ensure = getattr(self.support, "_ensure_initialized", None)
        if callable(ensure):
            ensure()
        return await self.support._get_db()

    async def ensure_persistent_pool(self, db: Any) -> None:
        await self.support._ensure_persistent_pool(db)

    async def build_mining_context(self, db: Any, *, codes=None) -> Any:
        return await self.support._build_mining_context(db=db, codes=codes)

    def install_quick_evidence_evaluators(self, db: Any, context: Any) -> Any:
        return self.support._install_quick_evidence_evaluators(db, context)

    async def search_candidates(self, context: Any, *, engines=None, candidate_count=30) -> list[Any]:
        return await self.support._engine_scheduler.search(
            context=context, engines=engines, candidate_count=candidate_count
        )

    async def evolve_candidates(self, candidates, context, *, generations=5, ic_evaluator=None):
        return await self.support._evolutionary_optimizer.evolve(
            candidates=candidates,
            context=context,
            generations=generations,
            ic_evaluator=ic_evaluator,
        )

    async def quick_filter_candidates(self, candidates, context):
        return await self.support._quick_filter_candidates(candidates, context)

    async def validate_batch(self, db, candidates, context):
        return await self.support._validate_batch(db, candidates, context)

    async def admit_batch(self, validated):
        return await self.support._active_pool.admit_batch(validated)

    async def persist_admitted_factors(self, db, admitted) -> None:
        await self.support._persist_admitted_factors(db, admitted)

    async def record_feedback(self, run_id, raw, evolved, validated, admitted) -> None:
        await self.support._record_feedback(run_id, raw, evolved, validated, admitted)

    async def reappraise_quarantine_factors(self, db, *, limit=200):
        return await self.support._reappraise_quarantine_factors(db, limit=limit)

    async def persist_mining_run(self, db, report) -> dict[str, Any]:
        return await self.support._persist_mining_run(db, report)

    def get_active_pool_size(self) -> int:
        return int(self.support._active_pool.size)

    def get_last_engines_used(self) -> list[str]:
        return list(getattr(self.support._engine_scheduler, "last_engines_used", []) or [])

    # --- maintenance ----------------------------------------------------------
    # Every private reach-through the maintenance cycle needs is contained here,
    # so the orchestrator can depend on the public protocol alone.

    async def run_decay_check(self, db: Any) -> dict[str, Any]:
        monitor = getattr(self.support, "_decay_monitor", None)
        if monitor is None or not callable(getattr(monitor, "daily_check", None)):
            return {"status": "skipped", "reason": "decay_monitor_unavailable"}
        return dict(
            await monitor.daily_check(self.support._active_pool, db=db) or {}
        )

    async def persist_decay_report(self, db: Any, report: dict[str, Any]) -> None:
        persist = getattr(self.support, "_persist_decay_report", None)
        if callable(persist):
            await persist(db, report)

    async def persist_decay_updates(self, db: Any, report: dict[str, Any]) -> None:
        persist = getattr(self.support, "_persist_decay_updates", None)
        if callable(persist):
            await persist(db, report)

    async def promote_quarantine_factors(self, db: Any) -> dict[str, Any]:
        promote = getattr(self.support, "_promote_quarantine_factors", None)
        if not callable(promote):
            return {"status": "skipped", "reason": "promotion_unavailable"}
        return dict(await promote(db) or {})

    async def run_qc_pipeline(self, db: Any) -> dict[str, Any]:
        pipeline = getattr(self.support, "_run_qc_pipeline", None)
        if not callable(pipeline):
            return {"status": "skipped", "reason": "qc_pipeline_unavailable"}
        return dict(await pipeline(db) or {})

    # --- QC / validation seams ------------------------------------------------

    async def _call_host_analysis(
        self,
        attribute: str,
        db: Any,
        factor: dict[str, Any],
        codes: list[str] | None,
    ) -> dict[str, Any]:
        runner = getattr(self.support, attribute, None)
        if not callable(runner):
            return {"status": "skipped", "reason": f"{attribute}_unavailable"}
        return dict(await runner(db, factor, codes) or {})

    async def run_factor_oos_validation(self, db, factor, codes=None):
        return await self._call_host_analysis("_run_factor_oos_validation", db, factor, codes)

    async def run_factor_group_backtest(self, db, factor, codes=None):
        return await self._call_host_analysis("_run_factor_group_backtest", db, factor, codes)

    async def run_factor_robustness_check(self, db, factor, codes=None):
        return await self._call_host_analysis("_run_factor_robustness_check", db, factor, codes)

    async def validate_factor_candidate(self, db, candidate, **kwargs):
        runner = getattr(self.support, "_validate_factor_candidate", None)
        if not callable(runner):
            return {"status": "skipped", "reason": "validation_pipeline_unavailable"}
        return dict(await runner(db, candidate, **kwargs) or {})

    def compile_factor_candidate(self, candidate: dict[str, Any]) -> dict[str, Any]:
        compiler = getattr(self.support, "_compile_factor_candidate", None)
        if not callable(compiler):
            return {"ok": False, "reason": "compiler_unavailable"}
        return dict(compiler(candidate) or {})

    # --- pool / gateway seams -------------------------------------------------

    async def load_factor_pool(self, db, *, statuses=None, limit=200):
        loader = getattr(self.support, "_load_factor_pool", None)
        if not callable(loader):
            return []
        return list(await loader(db, statuses=statuses, limit=limit) or [])

    def optimize_factor_weights(self, metrics, *, method="max_sharpe"):
        optimizer = getattr(self.support, "_optimize_factor_weights", None)
        if not callable(optimizer):
            return {"weights": {}, "reason": "optimizer_unavailable"}
        return dict(optimizer(metrics, method=method) or {})

    async def write_factor_performance(self, db, payload) -> None:
        writer = getattr(self.support, "_write_factor_performance", None)
        if callable(writer):
            await writer(db, payload)

    def get_factor_metrics(self, factor_ids: list[str]) -> dict[str, Any]:
        getter = getattr(self.support, "_get_factor_metrics", None)
        if callable(getter):
            return dict(getter(factor_ids) or {})
        # Fall back to the legacy two-level private access, contained here only.
        pool = getattr(self.support, "_active_pool", None)
        factors = getattr(pool, "_factors", None)
        if not isinstance(factors, dict):
            return {}
        return {
            factor_id: factors[factor_id]
            for factor_id in factor_ids
            if factor_id in factors
        }

    def get_factor_llm_provider(self) -> Any:
        loader = getattr(self.support, "_get_factor_llm_provider", None)
        return loader() if callable(loader) else None


class LegacySignalTrackerProvider:
    def __init__(self, support: Any, *, providers: RuntimeProviders | None = None):
        self.providers = providers if providers is not None else compatibility_providers()
        self.support = support

    async def get_db(self) -> Any:
        db = require_provider(self.providers.db_provider, "db_provider")()
        return await db if hasattr(db, "__await__") else db

    def get_default_universe(self) -> list[dict[str, Any]]:
        # Legacy trackers often return stock-code strings here.  Those codes
        # are signal-generation inputs, not strategy records, and must not be
        # merged into the application-layer strategy universe.
        return [
            item
            for item in list(self.support._get_default_universe())
            if isinstance(item, dict)
        ]

    async def load_executable_strategies(self, db, *, limit=500):
        return await self.support._load_executable_strategies_with_fallback(
            db, limit=limit, use_contract=True
        )

    async def load_runtime_submitted_strategies(self, db, *, limit=200):
        method = getattr(self.support, "_load_runtime_submitted_strategies", None)
        return await method(db, limit=limit) if callable(method) else []

    async def load_runtime_observation_strategies(self, db, *, limit=200):
        method = getattr(self.support, "_load_runtime_observation_strategies", None)
        return await method(db, limit=limit) if callable(method) else []

    async def get_klines(self, db, code, *, limit=200):
        method = getattr(self.support, "_get_klines_with_fallback", None)
        return await method(db, code, limit=limit) if callable(method) else []

    async def generate_signals(self, db, strategy, *, as_of: date):
        method = getattr(self.support, "_generate_signals", None)
        if callable(method):
            return await method(db, strategy, as_of=as_of)
        return {"signals_generated": 0}

    async def create_signal_event_snapshot(self, db, strategy, signal_result, *, as_of: date):
        method = getattr(self.support, "_create_signal_event_snapshot", None)
        if callable(method):
            return await method(db, strategy, signal_result, as_of=as_of)
        return {"snapshot_created": False}

    async def backfill_forward_returns(self, db, **kwargs):
        method = getattr(self.support, "backfill_forward_returns", None)
        if not callable(method):
            method = getattr(self.support, "_backfill_forward_returns", None)
        result = await method(db, **kwargs) if callable(method) else {}
        payload = dict(result or {})
        payload.setdefault("computed_count", int(payload.get("computed") or 0))
        return payload

    async def _incubation_result(self, db, strategies, *, as_of=None):
        factory = self.providers.strategy_incubation_service_factory
        service = factory() if factory is not None else None
        if service is None:
            return {}
        # ``as_of`` comes from the orchestrator's requested signal date. Using
        # the wall clock here meant a historical replay generated signals for the
        # requested date but wrote orders/NAV/metrics under today's date.
        return await service.process_strategies(
            db, strategies, signal_date=as_of or date.today()
        )

    async def sync_incubation_orders(self, db, strategies, *, as_of=None):
        result = await self._incubation_result(db, strategies, as_of=as_of)
        return {"orders_synced": result.get("orders_created", 0), "filled_count": result.get("orders_filled", 0)}

    async def sync_incubation_nav_snapshots(self, db, strategies, *, as_of=None):
        result = await self._incubation_result(db, strategies, as_of=as_of)
        return {"snapshots_created": result.get("nav_snapshots", 0)}

    async def sync_incubation_metrics(self, db, strategies, *, as_of=None):
        result = await self._incubation_result(db, strategies, as_of=as_of)
        return {"metrics_recorded": result.get("metrics_recorded", 0)}

    async def run_incubation_pipeline(self, db, strategies):
        factory = self.providers.strategy_incubation_pipeline_service_factory
        service = factory() if factory is not None else None
        result = await service.run_batch(db, strategies=strategies) if service else {}
        return {"snapshots_created": result.get("count", 0), "auto_promoted": result.get("auto_promoted", 0)}

    async def run_submitted_runtime_pipeline(self, db, strategies):
        factory = self.providers.strategy_incubation_pipeline_service_factory
        service = factory() if factory is not None else None
        if service:
            for strategy in strategies:
                await service.run_strategy(db, strategy)
        return {"snapshots_created": len(strategies) if service else 0}

    async def run_runtime_risk_scan(self, db, strategies):
        factory = self.providers.strategy_runtime_risk_service_factory
        service = factory() if factory is not None else None
        result = await service.scan(db, strategies, enforce_actions=True) if service else {}
        return {"events_detected": result.get("event_count", 0), "actions_taken": result.get("action_count", 0)}

    async def run_lifecycle_scan(self, db, strategies):
        del strategies
        runner = self.providers.strategy_lifecycle_scan_runner
        result = await runner(db) if callable(runner) else {}
        transitions = result.get("transitions", 0)
        return {**result, "transitions": (None if transitions is None else
                len(transitions) if isinstance(transitions, list) else int(transitions or 0))}

    async def reconcile_vector_registry(self, db, strategies):
        factory = self.providers.strategy_vector_governance_service_factory
        service = factory() if factory is not None else None
        result = await service.reconcile_registry(db, strategies=strategies) if service else {}
        return {"updates": result.get("registry_updated", 0)}

    async def snapshot_domain_projections(self, db, strategies):
        factory = self.providers.strategy_domain_projection_service_factory
        service = factory() if factory is not None else None
        result = await service.rebuild_batch(db, strategies=strategies) if service else {}
        return {"snapshots_created": result.get("count", 0)}

    def phase_timeout_seconds(self, phase_name: str) -> float:
        return float(self.support._phase_timeout_seconds(phase_name))

"""Provider abstraction for incubation runtime support services."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


def summarize_intake(result: dict[str, Any]) -> dict[str, Any]:
    """Retain source details and expose the protocol's count names."""
    partial = bool(result.get("errors")) or result.get("status") in {"partial", "failed", "error"}
    accepted = result.get("accepted_count", result.get("accepted", None if partial else 0))
    rejected = result.get("rejected_count", result.get("rejected", None if partial else 0))
    summary = {
        **result,
        "accepted_count": accepted,
        "rejected_count": rejected,
        "strategies_processed": accepted + rejected if accepted is not None and rejected is not None else None,
    }
    if result.get("errors"):
        if result.get("status") not in {"failed", "error"}:
            summary["status"] = "partial"
        summary.setdefault("reason", "incubation_intake_errors")
    return summary


@runtime_checkable
class IncubationRuntimeSupport(Protocol):
    """Protocol defining the support services required by incubation orchestrator.

    This protocol abstracts the concrete implementation details (intake, signal
    generation, forward verification, metrics recording, etc.) as provider
    contracts, allowing Strategy Factory to own the orchestration logic while
    delegating the actual implementation to host-provided services.
    """

    async def get_db(self) -> Any:
        """Return an initialized database connection.

        Public counterpart to the legacy ``_get_db``. Declaring it here removes
        the last private reach-through from the incubation orchestration path.
        """
        ...

    async def start_paper_runtime(self) -> None:
        """Start owned paper engines when enabled."""
        ...

    async def stop_paper_runtime(self) -> None:
        """Stop only the engines started by this host."""
        ...

    async def cleanup_rejected_positions(self, db: Any) -> dict[str, Any]:
        """Close rejected strategies' paper positions."""
        ...

    async def close_stale_paper_positions(
        self, db: Any, strategies: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Apply existing holding windows to open paper positions."""
        ...

    async def run_execution_audit_acceptance(
        self, db: Any, strategies: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Refresh execution verdicts before the pipeline."""
        ...

    async def scan_and_accept_strategies(self, db: Any) -> dict[str, Any]:
        """Scan for new strategies and accept them into incubation.

        Returns:
            dict with keys: accepted_count, rejected_count, intake_summary
        """
        ...

    async def list_incubating_strategies(self, db: Any, limit: int = 100) -> list[dict[str, Any]]:
        """List all strategies currently in incubation stage."""
        ...

    async def list_paper_observation_strategies(self, db: Any, limit: int = 100) -> list[dict[str, Any]]:
        """List all strategies in paper (warmup) observation stage."""
        ...

    async def list_diagnostic_observation_strategies(self, db: Any, limit: int = 50) -> list[dict[str, Any]]:
        """List all strategies in diagnostic observation stage."""
        ...

    async def generate_signals(self, db: Any, strategy: dict[str, Any]) -> dict[str, Any]:
        """Generate trading signals for a strategy.

        Returns:
            dict with keys: signals_generated, signal_ids
        """
        ...

    async def verify_forward_returns(
        self, db: Any, strategy: dict[str, Any]
    ) -> dict[str, Any]:
        """Verify forward returns for a strategy's historical signals.

        Returns:
            dict with keys: verified_count, hit_rate, avg_return
        """
        ...

    async def record_metrics(
        self,
        db: Any,
        strategy: dict[str, Any],
        verification: dict[str, Any],
    ) -> dict[str, Any]:
        """Record performance metrics for a strategy.

        Returns:
            dict with keys: metrics_recorded, timestamp
        """
        ...

    async def get_read_only_db(self) -> Any:
        """Open an existing read-only connection without schema initialization."""
        ...

    async def run_pipeline(self, db: Any, strategies: list[dict[str, Any]]) -> dict[str, Any]:
        """Evaluate the verified execution cohort and persist lifecycle reviews."""
        ...

    async def generate_hit_rate_report(
        self, db: Any, strategies: list[dict[str, Any]],
        verifications: dict[str, dict[str, Any]], pipeline_result: dict[str, Any],
        *, trade_prediction_result: dict[str, Any], report_date: Any = None, persist: bool = True,
    ) -> dict[str, Any]:
        """Aggregate measured evidence; persist=False makes reporting read-only."""
        ...

    async def write_feedback(self, db: Any, report: dict[str, Any]) -> dict[str, Any]:
        """Persist the report's factory feedback and control recommendations."""
        ...

    async def settle_strategy_orders(
        self,
        db: Any,
        strategy: dict[str, Any],
        signal_result: dict[str, Any],
    ) -> dict[str, Any]:
        """Settle pending orders for a strategy (paper trading).

        Returns:
            dict with keys: filled_count, rejected_count, settlement_details
        """
        ...

    async def run_recompile_remediation(self, db: Any) -> dict[str, Any]:
        """Run recompile remediation for observe-pool strategies.

        Returns:
            dict with keys: recompiled_count, promoted_count
        """
        ...

    async def verify_trade_predictions(self, db: Any) -> dict[str, Any]:
        """Run daily trade prediction verification.

        Returns:
            dict with keys: verified_count, accuracy
        """
        ...

    async def write_daily_predictions(
        self,
        db: Any,
        strategy: dict[str, Any],
        signal_result: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist predictions for signals already generated in this cycle."""
        ...

    async def score_horizon_predictions(self, db: Any) -> dict[str, Any]:
        """Score pending predictions using the net-of-cost horizon contract."""
        ...

    async def run_calibration(self, db: Any) -> dict[str, Any]:
        """Evaluate calibration start gates and fit only an eligible model."""
        ...

    async def evaluate_selective_gate(
        self,
        db: Any,
        *,
        signal_date: Any,
    ) -> dict[str, Any]:
        """Persist selective decisions for a target session."""
        ...

    async def run_accelerator(
        self, db: Any, strategies: list[dict[str, Any]],
        verifications: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """Run incubation accelerator to fast-track high-quality strategies.

        Returns:
            dict with keys: accelerated_count, promoted_count
        """
        ...

    async def monitor_alerts(self, db: Any) -> dict[str, Any]:
        """Monitor and process incubation alerts.

        Returns:
            dict with keys: alerts_processed, critical_count
        """
        ...


__all__ = ["IncubationRuntimeSupport", "summarize_intake"]

"""Adapt research outcomes to the existing MCP metadata contract."""
import time
from datetime import datetime

from ...services.factors.research import ResearchResult
from ...utils import fail as failure_response, ok as success_response
from ..manager_protocol import build_manager_meta


def research_response(result: ResearchResult, ok, fail) -> dict:
    if result.error is None:
        return ok(result.data, source_chain=result.source_chain)
    response = fail(result.error, source_chain=result.source_chain)
    if result.data is not None:
        response["data"] = result.data
    return response

def quant_metadata(action, *, started_at, source_chain=None, data_timestamp=None, options=None):
    params = options or {}
    as_of = params.get("as_of", "")
    return build_manager_meta(
        tool_name="quant_manager", action=action, started_at=started_at,
        source_chain=source_chain or ["quant_manager"], data_timestamp=data_timestamp,
        tool_version="v1.2",
        extra={
            "as_of": as_of, "adjust": params.get("adjust", ""),
            "price_source_policy": params.get("price_source_policy", "auto"),
            "explain": params.get("explain", True), "strict_mode": params.get("strict_mode", False),
            "dry_run": bool(params.get("_dry_run", False)),
            "pit": {"as_of": as_of or None, "pit_passed": bool(as_of)},
        },
    )


def scheduler_result(result):
    """Reconstruct the nested mining envelope without changing scheduler state."""
    raw = result.get("llm_mining") if isinstance(result, dict) else None
    if not isinstance(raw, dict) or "source_chain" not in raw or "meta" in raw:
        return result
    payload = {key: value for key, value in raw.items() if key not in {"latency_ms", "source_chain"}}
    response = success_response(raw.get("data")) if raw.get("success") else failure_response(raw.get("error"))
    response.update(payload)
    timestamp = datetime.fromisoformat(response["timestamp"])
    meta = quant_metadata(
        "llm_factor_mining", started_at=time.perf_counter(), source_chain=raw["source_chain"],
        data_timestamp=timestamp.date().isoformat(),
    )
    meta["latency_ms"] = raw.get("latency_ms", 0)
    # Repeated status reads identify the same generation, even after midnight.
    if result.get("run_id"):
        trace = f"quant_manager:llm_factor_mining:{int(timestamp.timestamp() * 1000)}"
        meta["trace_id"] = trace
        meta["audit_event_id"] = f"audit:{trace}:{result['run_id'].rsplit('_', 1)[-1]}"
    return {**result, "llm_mining": {**response, "meta": meta}}


def scheduler_status(scheduler):
    status = dict(scheduler.status() or {})
    if "last_result" in status:
        status["last_result"] = scheduler_result(status["last_result"])
    return status

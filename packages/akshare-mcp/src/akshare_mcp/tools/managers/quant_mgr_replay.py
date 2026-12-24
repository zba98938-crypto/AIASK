"""Replay, feature-store, and history handlers for quant_manager artifacts."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable
from uuid import uuid4


from ...services import get_artifact_async, list_artifacts_async, register_artifact
from ...storage import get_db
from typing import Awaitable

QuantManagerCall = Callable[..., Awaitable[dict]]
from akshare_mcp.services.factors.alternatives import _as_code_list, _filter_quant_artifacts, _safe_float


async def handle_feature_store(
    *,
    kw: dict[str, Any],
    code: str | None,
    ok: Callable[..., dict],
    fail: Callable[..., dict],
    quant_manager_call: QuantManagerCall,
) -> dict:
    op = str(kw.get("op", "list") or "list").strip().lower()
    if op in {"snapshot", "create"}:
        codes = _as_code_list(kw.get("codes"))
        if not codes and code:
            codes = [code]
        if not codes:
            return fail("feature_store snapshot 需要 code 或 codes")

        factors = kw.get(
            "factors",
            [
                "momentum",
                "value",
                "quality",
                "volatility",
                "liquidity",
                "sentiment",
                "event",
                "capital_flow",
                "alternative_composite",
            ],
        )
        snapshot_rows = []
        for one_code in codes:
            fac_res = await quant_manager_call(action="calculate_factors", code=one_code, factors=factors)
            if fac_res.get("success"):
                snapshot_rows.append(
                    {
                        "code": one_code,
                        "factors": fac_res.get("data", {}).get("factors", {}),
                        "composite_score": fac_res.get("data", {}).get("composite_score"),
                    }
                )

        artifact_id = str(kw.get("artifact_id") or f"feature_store_{int(time.time())}_{uuid4().hex[:8]}")
        payload = {
            "artifact_id": artifact_id,
            "strategy": "feature_store_snapshot",
            "strategy_version": "p2.v1",
            "code": ",".join(codes[:5]),
            "snapshot_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "codes": codes,
            "factors": factors,
            "rows": snapshot_rows,
            "count": len(snapshot_rows),
        }
        register_artifact(payload)
        return ok(
            {"op": "snapshot", "artifact_id": artifact_id, "count": len(snapshot_rows), "codes": codes},
            source_chain=["quant_manager.calculate_factors", "services.artifact_registry"],
        )

    if op in {"get", "detail"}:
        artifact_id = str(kw.get("artifact_id") or "").strip()
        if not artifact_id:
            return fail("feature_store get 需要 artifact_id")
        artifact = await get_artifact_async(artifact_id)
        if not artifact:
            return fail(f"artifact not found: {artifact_id}")
        return ok({"op": "get", "artifact": artifact}, source_chain=["services.artifact_registry"])

    if op in {"list", "ls"}:
        limit = int(kw.get("limit", 20) or 20)
        items = await list_artifacts_async(limit=max(1, min(200, limit)))
        filtered = _filter_quant_artifacts(items if isinstance(items, list) else [])
        return ok({"op": "list", "items": filtered, "count": len(filtered)}, source_chain=["services.artifact_registry"])

    if op in {"track", "log"}:
        artifact_id = str(kw.get("artifact_id") or f"quant_exp_{int(time.time())}_{uuid4().hex[:8]}")
        payload = {
            "artifact_id": artifact_id,
            "strategy": "quant_experiment",
            "strategy_version": str(kw.get("strategy_version") or "p2.v1"),
            "code": str(kw.get("code") or code or ""),
            "name": str(kw.get("name") or ""),
            "params": kw.get("params") if isinstance(kw.get("params"), dict) else {},
            "metrics": kw.get("metrics") if isinstance(kw.get("metrics"), dict) else {},
            "notes": str(kw.get("notes") or ""),
            "tracked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        register_artifact(payload)
        return ok({"op": "track", "artifact_id": artifact_id}, source_chain=["services.artifact_registry"])

    return fail("Unknown feature_store op. Supported: snapshot|get|list|track")


async def handle_replay_experiment(
    *,
    kw: dict[str, Any],
    ok: Callable[..., dict],
    fail: Callable[..., dict],
    quant_manager_call: QuantManagerCall,
) -> dict:
    artifact_id = str(kw.get("artifact_id") or "").strip()
    if not artifact_id:
        return fail("需要 artifact_id")

    artifact = await get_artifact_async(artifact_id)
    if not artifact:
        return fail(f"artifact not found: {artifact_id}")

    strategy = str(artifact.get("strategy") or "").lower()
    payload = artifact.get("payload") if isinstance(artifact.get("payload"), dict) else artifact
    if strategy != "quant_automl_discovery":
        return fail(f"artifact {artifact_id} is not quant_automl_discovery")

    params = payload.get("params", {}) if isinstance(payload, dict) else {}
    replay_codes = _as_code_list(payload.get("codes")) or _as_code_list(params.get("codes")) or _as_code_list(kw.get("codes"))
    if not replay_codes:
        return fail("replay requires codes in artifact or kwargs")

    replay_action = await quant_manager_call(
        action="automl_discovery",
        kwargs={
            "codes": replay_codes,
            "horizon_days": params.get("horizon_days", 10),
            "lookback_bars": params.get("lookback_bars", 160),
            "top_k_features": params.get("top_k_features", 6),
            "train_ratio": params.get("train_ratio", 0.7),
            "include_alternative": params.get("include_alternative", True),
            "alt_lookback_days": params.get("alt_lookback_days", 30),
            "persist_artifact": False,
            "run_anchor_oos": bool(kw.get("run_anchor_oos", True)),
        },
    )
    if not replay_action.get("success"):
        return replay_action

    old_metrics = (payload.get("metrics") or {}) if isinstance(payload, dict) else {}
    new_metrics = replay_action.get("data", {}).get("metrics", {})
    metric_delta = {}
    for metric_name in ("test_ic", "hit_rate", "long_short_return"):
        old_value = _safe_float(old_metrics.get(metric_name), 0.0)
        new_value = _safe_float(new_metrics.get(metric_name), 0.0)
        metric_delta[metric_name] = {"old": old_value, "new": new_value, "delta": float(new_value - old_value)}

    return ok(
        {
            "artifact_id": artifact_id,
            "replay_metrics": new_metrics,
            "metric_delta": metric_delta,
            "replay_result": replay_action.get("data"),
        },
        source_chain=["services.artifact_registry", "quant_manager.automl_discovery"],
    )


async def handle_factor_ic_history(
    *,
    kw: dict[str, Any],
    ok: Callable[..., dict],
    fail: Callable[..., dict],
    get_db_fn: Callable[[], Any] = get_db,
) -> dict:
    factor_name = str(kw.get("factor_name", "")).strip()
    period = str(kw.get("period", "20"))
    limit = min(max(int(kw.get("limit", 60)), 1), 500)
    if not factor_name:
        return fail("factor_name is required")
    db = get_db_fn()
    rows = await db.get_factor_ic_history(factor_name, period, limit)
    return ok(
        {
            "factor_name": factor_name,
            "period": period,
            "history": [
                {
                    "date": str(row.get("ic_date", "")),
                    "ic_value": row.get("ic_value"),
                    "rank_ic": row.get("rank_ic"),
                    "stock_count": row.get("stock_count"),
                }
                for row in rows
            ],
            "count": len(rows),
        }
    )

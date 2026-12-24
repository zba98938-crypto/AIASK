"""Execute one retraining plan with explicit replay and validation dependencies."""
from __future__ import annotations

from copy import deepcopy
import time
from typing import Any, Callable
from uuid import uuid4

from akshare_mcp.services import get_artifact_async, register_artifact_async
from ..alternatives import _as_code_list, _safe_float
from .results import ResearchResult, _payload_from_artifact_row
from .catalog import (
    MODEL_RETRAIN_PLAN_STRATEGY,
    MODEL_RETRAIN_PLAN_VERSION,
    MODEL_RETRAIN_RUN_STRATEGY,
    MODEL_RETRAIN_RUN_VERSION,
    _coerce_bool,
    _now_iso,
    _persist_model_registry_entry,
)


async def execute_retrain(kw: dict, *, replay: Callable, validate: Callable) -> ResearchResult:
    plan_artifact_id = str(kw.get("artifact_id") or "").strip()
    if not plan_artifact_id:
        return ResearchResult.failure("execute_retrain 需要 retrain plan artifact_id")
    plan_artifact = await get_artifact_async(plan_artifact_id)
    if not plan_artifact:
        return ResearchResult.failure(f"retrain plan not found: {plan_artifact_id}")
    if str(plan_artifact.get("strategy") or "").strip().lower() != MODEL_RETRAIN_PLAN_STRATEGY:
        return ResearchResult.failure(f"artifact {plan_artifact_id} is not {MODEL_RETRAIN_PLAN_STRATEGY}")

    plan_payload = _payload_from_artifact_row(plan_artifact)
    codes = _as_code_list(kw.get("codes")) or _as_code_list(plan_payload.get("codes"))
    lookback_bars = max(120, min(int(kw.get("lookback_bars", 220) or 220), 500))
    horizon_days = max(3, min(int(kw.get("horizon_days", 10) or 10), 30))
    max_dates = max(20, min(int(kw.get("max_dates", 60) or 60), 120))
    write_memory = _coerce_bool(kw.get("write_memory"), False)
    update_registry = _coerce_bool(kw.get("update_registry"), True)
    execution_mode = str(kw.get("execution_mode") or plan_payload.get("execution_mode") or "manual").strip().lower() or "manual"

    replay_artifact_ids: list[str] = []
    validation_artifact_ids: list[str] = []
    registry_artifact_ids: list[str] = []
    replay_run_count = 0
    validation_run_count = 0
    registry_update_count = 0
    target_models = [dict(item or {}) for item in list(plan_payload.get("target_models") or []) if isinstance(item, dict)]
    if _coerce_bool(kw.get("dry_run"), False) or _coerce_bool(kw.get("_dry_run"), False):
        return ResearchResult({
            "op": "execute_retrain", "dry_run": True, "artifact_id": None, "plan": plan_payload,
            "run": {
                "status": "dry_run", "plan_id": plan_artifact_id, "execution_mode": execution_mode,
                "codes": list(codes), "replay_artifact_ids": [], "validation_artifact_ids": [],
                "registry_artifact_ids": [], "failures": [],
                "execution_summary": {
                    "target_model_count": len(target_models), "replay_run_count": 0,
                    "validation_run_count": 0, "registry_update_count": 0, "failed_target_count": 0,
                },
            },
        }, source_chain=["services.artifact_registry"])

    failures: list[dict[str, Any]] = []

    for target_model in target_models:
        source_generation_artifact_id = str(target_model.get("source_generation_artifact_id") or "").strip()
        if not source_generation_artifact_id:
            failures.append(
                {
                    "artifact_id": target_model.get("artifact_id"),
                    "error": "missing source_generation_artifact_id",
                }
            )
            continue
        replay_resp = (await replay({
                "artifact_id": source_generation_artifact_id,
                "codes": codes,
                "lookback_bars": lookback_bars,
                "horizon_days": horizon_days,
                "max_dates": max_dates,
                "write_memory": write_memory,
                "persist_artifact": True,
        })).report()
        if not replay_resp.get("success"):
            failures.append(
                {
                    "artifact_id": target_model.get("artifact_id"),
                    "error": replay_resp.get("error") or replay_resp.get("message") or "replay_factor_episode failed",
                }
            )
            continue

        replay_data = replay_resp.get("data") if isinstance(replay_resp.get("data"), dict) else {}
        replay_artifact_id = str(replay_data.get("artifact_id") or "").strip()
        if replay_artifact_id:
            replay_artifact_ids.append(replay_artifact_id)
        replay_run_count += 1

        source_artifact = await get_artifact_async(source_generation_artifact_id)
        source_payload = _payload_from_artifact_row(source_artifact or {})
        source_candidates = [dict(item or {}) for item in list(source_payload.get("candidates") or []) if isinstance(item, dict)]
        validated_outcomes = [
            dict(item or {})
            for item in list(replay_data.get("outcomes") or [])
            if isinstance(item, dict) and str(item.get("status") or "").strip().lower() == "validated"
        ]
        validated_outcomes.sort(key=lambda item: _safe_float(item.get("total_score"), 0.0), reverse=True)
        if not validated_outcomes:
            continue

        best_outcome = validated_outcomes[0]
        candidate_index = int(best_outcome.get("candidate_index", 0) or 0)
        if candidate_index < 0 or candidate_index >= len(source_candidates):
            failures.append(
                {
                    "artifact_id": target_model.get("artifact_id"),
                    "error": f"candidate_index out of range: {candidate_index}",
                }
            )
            continue

        validation_resp = (await validate({
                "candidate": source_candidates[candidate_index],
                "codes": codes,
                "lookback_bars": lookback_bars,
                "horizon_days": horizon_days,
                "max_dates": max_dates,
                "write_memory": write_memory,
                "persist_artifact": True,
        })).report()
        if not validation_resp.get("success"):
            failures.append(
                {
                    "artifact_id": target_model.get("artifact_id"),
                    "error": validation_resp.get("error") or validation_resp.get("message") or "validate_factor_candidate failed",
                }
            )
            continue

        validation_run_count += 1
        validation_data = validation_resp.get("data") if isinstance(validation_resp.get("data"), dict) else {}
        validation_artifact_id = str(validation_data.get("artifact_id") or "").strip()
        if validation_artifact_id:
            validation_artifact_ids.append(validation_artifact_id)

        if update_registry and validation_artifact_id:
            validation_item = {
                "artifact_id": validation_artifact_id,
                "codes": list(codes),
                "source_generation_artifact_id": source_generation_artifact_id,
                "candidate": {
                    "name": source_candidates[candidate_index].get("name"),
                    "family": source_candidates[candidate_index].get("family"),
                },
                "rating": dict(validation_data.get("rating") or {}),
            }
            registry_entry = await _persist_model_registry_entry(
                validation_item=validation_item,
                deployment_stage="challenger",
                review_status="retrain",
                review_rank=1,
                comparison_to_champion={"source_plan_id": plan_artifact_id},
            )
            registry_artifact_ids.append(str(registry_entry.get("artifact_id") or ""))
            registry_update_count += 1

    completed = validation_run_count > 0 and not failures
    status = "completed" if completed else ("partial" if validation_run_count > 0 else "failed")
    run_artifact_id = str(kw.get("output_artifact_id") or f"quant_retrain_run_{int(time.time())}_{uuid4().hex[:8]}")
    created_at = _now_iso()
    run_payload = {
        "artifact_id": run_artifact_id,
        "action": "model_registry",
        "op": "execute_retrain",
        "plan_id": plan_artifact_id,
        "source_plan_artifact_id": plan_artifact_id,
        "status": status,
        "execution_mode": execution_mode,
        "codes": list(codes),
        "replay_artifact_ids": replay_artifact_ids,
        "validation_artifact_ids": validation_artifact_ids,
        "registry_artifact_ids": registry_artifact_ids,
        "failures": failures,
        "execution_summary": {
            "target_model_count": len(target_models),
            "replay_run_count": replay_run_count,
            "validation_run_count": validation_run_count,
            "registry_update_count": registry_update_count,
            "failed_target_count": len(failures),
        },
        "created_at": created_at,
        "updated_at": created_at,
    }
    await register_artifact_async(
        {
            "artifact_id": run_artifact_id,
            "strategy": MODEL_RETRAIN_RUN_STRATEGY,
            "strategy_version": MODEL_RETRAIN_RUN_VERSION,
            "code": ",".join(list(codes)[:5]),
            "payload": run_payload,
            "created_at": created_at,
        }
    )

    updated_plan_payload = {
        **deepcopy(plan_payload),
        "status": "completed" if status == "completed" else plan_payload.get("status", "planned"),
        "last_run_status": status,
        "last_run_artifact_id": run_artifact_id,
        "run_count": int(plan_payload.get("run_count", 0) or 0) + 1,
        "updated_at": _now_iso(),
    }
    await register_artifact_async(
        {
            "artifact_id": plan_artifact_id,
            "strategy": MODEL_RETRAIN_PLAN_STRATEGY,
            "strategy_version": str(plan_artifact.get("strategy_version") or MODEL_RETRAIN_PLAN_VERSION),
            "code": plan_artifact.get("code") or ",".join(list(updated_plan_payload.get("codes") or [])[:5]),
            "payload": updated_plan_payload,
            "created_at": plan_artifact.get("created_at") or plan_payload.get("created_at") or created_at,
        }
    )
    return ResearchResult(
        {"op": "execute_retrain", "artifact_id": run_artifact_id, "plan": updated_plan_payload, "run": run_payload},
        source_chain=["services.artifact_registry", "quant_manager.replay_factor_episode", "quant_manager.validate_factor_candidate", "quant_manager.model_registry"],
    )

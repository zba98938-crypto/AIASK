"""Measure dataset completeness and build the validation checkpoint."""
from __future__ import annotations

import time
from typing import Any

from ...services.lineage_tracker import LineageContext
from ...services.market.data_quality import build_quality_meta, infer_missing_fields
from ..manager_protocol import fail_with_meta, ok_with_meta
from ..pit_middleware import build_pit_meta_simple
from ._shared import _persist_optional_artifact


async def data_quality_workflow(
    dataset_id: str | None = None,
    records: list[dict[str, Any]] | None = None,
    required_fields: list[str] | None = None,
    as_of_field: str | None = None,
    as_of_value: str | None = None,
    source: str = "workflow.input",
    source_chain: list[str] | None = None,
    minimum_quality_threshold: float = 0.95,
    persist_artifact: bool = False,
    output_artifact_id: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    rows = list(records or [])
    required = [str(item).strip() for item in list(required_fields or []) if str(item).strip()]
    chain = [str(item).strip() for item in list(source_chain or ["workflow.data_quality"]) if str(item).strip()]
    lineage_ctx = LineageContext.create("data_quality_workflow", dataset_id=dataset_id)
    missing_counter: dict[str, int] = {field: 0 for field in required}
    failed_row_indices: list[int] = []

    try:
        import json as _json
        from ...services.adapters.data_validation_adapter import get_data_validation_adapter

        # F-N43-5 fix (诊断报告 §N43): 空 records 跨工具语义统一。
        # 历史问题: data_quality_workflow(records=[]) → success=true/accepted_ratio=1.0
        # （真空通过，误导），而 data_validation(records=[]) → 干净 PARAM_ERROR。
        # 修复: 与 data_validation 对齐，空 records 返回标准化 PARAM_ERROR（拒绝而非真空通过）。
        if not rows:
            return fail_with_meta(
                "records is required and must be a non-empty array of objects",
                tool_name="data_quality_workflow",
                action="validate",
                started_at=started_at,
                source_chain=chain,
                error_code="PARAM_ERROR",
                extra_meta={
                    "quality": {"status": "failed", "workflow": "data_quality_workflow", "reason": "empty_records"},
                    "side_effect": {"level": "read_only", "target": dataset_id or "dataset", "confirmation_required": False},
                    "lineage": lineage_ctx.to_meta(),
                    "degraded": True,
                },
            )

        for idx, row in enumerate(rows):
            missing = infer_missing_fields(row, required)
            if missing:
                failed_row_indices.append(idx)
            for field in missing:
                missing_counter[field] = missing_counter.get(field, 0) + 1

        accepted_count = len(rows) - len(failed_row_indices)
        ratio = 1.0 if not rows else accepted_count / len(rows)
        adapter = get_data_validation_adapter(prefer_gx=True)
        validation_result = adapter.validate_dataset(
            rows,
            {
                "required_fields": required,
                # F-N43-4 fix: 让校验子系统也逐行校验 required 字段的内容非空，
                # 与上面字段级 accepted_ratio 保持一致，消除「0.6 失败 vs 1.0 通过」互斥。
                "non_null_fields": required,
                "min_record_count": 1 if rows else 0,
                "min_quality_threshold": minimum_quality_threshold,
            },
        )
        checkpoint = adapter.create_checkpoint(
            checkpoint_name=f"{dataset_id or 'dataset'}_runtime_checkpoint",
            validation_results=[validation_result],
        )
        minimum_quality_passed = ratio >= float(minimum_quality_threshold) and bool(validation_result.passed)
        representative_asof = as_of_value
        if representative_asof is None and as_of_field:
            for row in rows:
                if isinstance(row, dict) and row.get(as_of_field):
                    representative_asof = row.get(as_of_field)
                    break

        quality_meta = build_quality_meta(
            source=source,
            source_chain=chain,
            asof_value=representative_asof,
            missing_fields=[field for field, count in missing_counter.items() if count > 0],
            degraded=not minimum_quality_passed,
            success=True,
            accepted_count=accepted_count,
            rejected_count=len(failed_row_indices),
            minimum_quality_threshold=minimum_quality_threshold,
            minimum_quality_passed=minimum_quality_passed,
        )
        quality_meta["validation_backend_requested"] = validation_result.backend_requested
        quality_meta["validation_backend_used"] = validation_result.backend_used
        quality_meta["validation_fallback_used"] = validation_result.fallback_used
        quality_meta["validation_fallback_reason"] = validation_result.fallback_reason

        validation_payload = validation_result.to_dict()
        checkpoint_payload = dict(checkpoint or {})
        checkpoint_payload["validations"] = list(checkpoint_payload.get("validations") or [])[:3]

        payload = {
            "workflow": "data_quality_workflow",
            "dataset_id": dataset_id,
            "row_count": len(rows),
            "required_fields": required,
            "failed_row_indices": failed_row_indices[:50],
            "missing_by_field": missing_counter,
            "accepted_ratio": round(ratio, 6),
            "quality_meta": quality_meta,
            "validation_result": validation_payload,
            "checkpoint": checkpoint_payload,
            "remediation_hints": [
                "补齐 required_fields 中缺失最多的字段",
                "为每条记录补充统一的 as_of 时间或日期字段",
                "若当前快照仅为抽样，请在写入下游前补做全量校验",
            ],
        }
        payload = _json.loads(_json.dumps(payload, ensure_ascii=False, default=str))

        persisted_artifact_id = await _persist_optional_artifact(
            enabled=bool(persist_artifact),
            artifact_id=output_artifact_id,
            strategy="dataset_quality_snapshot",
            payload={
                "artifact_type": "dataset_quality_snapshot",
                "dataset_id": dataset_id,
                "quality": quality_meta,
                "payload": payload,
            },
        )
        if persisted_artifact_id:
            payload["artifact_id"] = persisted_artifact_id

        if persisted_artifact_id:
            lineage_ctx.set_artifact(persisted_artifact_id)

        return ok_with_meta(
            payload,
            tool_name="data_quality_workflow",
            action="validate",
            started_at=started_at,
            source_chain=chain,
            extra_meta={
                "quality": quality_meta,
                "side_effect": {
                    "level": "stateful" if persisted_artifact_id else "read_only",
                    "target": persisted_artifact_id or (dataset_id or "dataset"),
                    "confirmation_required": False,
                    "idempotent": not bool(persisted_artifact_id),
                },
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "degraded": not minimum_quality_passed or bool(validation_result.fallback_used),
            },
        )
    except Exception as exc:
        return fail_with_meta(
            str(exc),
            tool_name="data_quality_workflow",
            action="validate",
            started_at=started_at,
            source_chain=chain,
            error_code="INTERNAL_ERROR",
            extra_meta={
                "quality": {"status": "failed", "workflow": "data_quality_workflow"},
                "side_effect": {"level": "stateful" if persist_artifact or output_artifact_id else "read_only", "target": dataset_id or "dataset"},
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "degraded": True,
            },
        )

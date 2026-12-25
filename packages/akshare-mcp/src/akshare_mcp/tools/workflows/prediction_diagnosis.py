"""Validate observed outcomes and diagnose probability calibration and uncertainty."""
from __future__ import annotations

import logging
import time
from typing import Any

from ...services.lineage_tracker import LineageContext
from ..manager_protocol import fail_with_meta, ok_with_meta
from ..pit_middleware import build_pit_meta_simple
from ._shared import _persist_optional_artifact, _safe_float

logger = logging.getLogger(__name__)


_BINARY_LABEL_TRUE = {"1", "true", "t", "yes", "y", "hit", "correct", "success", "positive"}
_BINARY_LABEL_FALSE = {"0", "false", "f", "no", "n", "miss", "incorrect", "failure", "negative"}


def _normalize_binary_outcomes(values: list[Any] | None) -> list[float]:
    normalized: list[float] = []
    for index, item in enumerate(list(values or [])):
        if isinstance(item, bool):
            normalized.append(1.0 if item else 0.0)
            continue
        numeric = _safe_float(item)
        if numeric is not None:
            if numeric in {0.0, 1.0}:
                normalized.append(float(numeric))
                continue
            raise ValueError(
                f"labels/outcomes must contain binary observed outcomes (0/1); "
                f"received {item!r} at index {index}"
            )
        text = str(item or "").strip().lower()
        if text in _BINARY_LABEL_TRUE:
            normalized.append(1.0)
            continue
        if text in _BINARY_LABEL_FALSE:
            normalized.append(0.0)
            continue
        raise ValueError(
            "labels/outcomes must be binary observed outcomes aligned 1:1 with probabilities. "
            f"Unsupported label at index {index}: {item!r}. "
            "Class-name labels like ['up', 'flat', 'down'] are not supported by this workflow."
        )
    return normalized


async def prediction_diagnosis_workflow(
    probabilities: list[float] | None = None,
    labels: list[Any] | None = None,
    outcomes: list[Any] | None = None,
    raw_scores: list[float] | None = None,
    method: str = "raw",
    platt_a: float = 1.0,
    platt_b: float = 0.0,
    coverage_target: float = 0.9,
    dataset_id: str | None = None,
    run_id: str | None = None,
    persist_artifact: bool = False,
    output_artifact_id: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    from ...services.probability_calibration import (
        build_calibration_quality_report,
        calibrate_probability_series,
        estimate_prediction_interval,
        isotonic_calibrate,
        platt_scale,
    )
    from ...services.adapters.mapie_adapter import get_conformal_adapter

    started_at = time.perf_counter()
    workflow_method = str(method or "raw").strip().lower()
    source_chain = ["workflow.prediction_diagnosis", "service.probability_calibration"]
    lineage_ctx = LineageContext.create(
        "prediction_diagnosis_workflow",
        dataset_id=dataset_id,
    )
    try:
        # F-N43-1 fix (诊断报告 §N43): 空数组/缺失 probabilities 返回标准化 PARAM_ERROR，
        # 而非暴露裸 Pydantic 'Field required' 校验栈（签名已改为 Optional 让请求进入业务层）。
        if not probabilities:
            return fail_with_meta(
                "probabilities is required and must be a non-empty array of numbers in [0, 1]",
                tool_name="prediction_diagnosis_workflow",
                action=workflow_method,
                started_at=started_at,
                source_chain=source_chain,
                error_code="PARAM_ERROR",
                extra_meta={
                    "quality": {"status": "failed", "workflow": "prediction_diagnosis_workflow"},
                    "side_effect": {"level": "read_only", "target": "prediction_inputs", "confirmation_required": False},
                    "lineage": {"dataset_id": dataset_id, "run_id": run_id},
                    "degraded": True,
                },
            )
        probs = [float(item) for item in list(probabilities or [])]
        if any((value < 0.0 or value > 1.0) for value in probs):
            return fail_with_meta(
                "probabilities must stay within [0, 1]",
                tool_name="prediction_diagnosis_workflow",
                action=workflow_method,
                started_at=started_at,
                source_chain=source_chain,
                error_code="PARAM_ERROR",
                extra_meta={
                    "quality": {"status": "failed", "workflow": "prediction_diagnosis_workflow"},
                    "side_effect": {"level": "read_only", "target": "prediction_inputs", "confirmation_required": False},
                    "lineage": {"dataset_id": dataset_id, "run_id": run_id},
                    "degraded": True,
                },
            )
        label_values = outcomes if outcomes is not None else labels
        ys = _normalize_binary_outcomes(label_values)
        if not probs or len(probs) != len(ys):
            return fail_with_meta(
                "probabilities and labels/outcomes must be non-empty and share the same length",
                tool_name="prediction_diagnosis_workflow",
                action=workflow_method,
                started_at=started_at,
                source_chain=source_chain,
                error_code="PARAM_ERROR",
                extra_meta={
                    "quality": {"status": "failed", "workflow": "prediction_diagnosis_workflow"},
                    "side_effect": {"level": "read_only", "target": "prediction_inputs", "confirmation_required": False},
                    "lineage": {"dataset_id": dataset_id, "run_id": run_id},
                    "degraded": True,
                },
            )

        # P2-4.3.7 fix(诊断报告 §4.3.7):sample_size<30 强制 reject
        # 历史问题:method=platt 但 sample=5 时 sklearn+mapie 双重降级 silent 输出 platt_a/b 校准建议
        # 修复:sample<30 时 fail-graceful,不输出不可信的 calibration 建议
        if len(probs) < 30:
            return fail_with_meta(
                f"insufficient_sample_size={len(probs)}<30: calibration unreliable, "
                f"refusing to compute platt/isotonic. Increase samples or use method='raw'.",
                tool_name="prediction_diagnosis_workflow",
                action=workflow_method,
                started_at=started_at,
                source_chain=source_chain,
                error_code="INSUFFICIENT_SAMPLES",
                extra_meta={
                    "quality": {
                        "status": "rejected_sample_too_small",
                        "sample_size": len(probs),
                        "minimum_required": 30,
                    },
                    "side_effect": {"level": "read_only", "confirmation_required": False},
                    "lineage": {"dataset_id": dataset_id, "run_id": run_id},
                    "degraded": True,
                },
            )

        calibration_result = None
        report_method = workflow_method
        # F-N43-2 fix (诊断报告 §N43): 当用户显式传入 platt_a/platt_b 且 method='platt' 时，
        # 应用「固定系数」Platt 缩放 sigmoid(a*x+b)，而非让 builtin 自拟 sigmoid 无视用户系数。
        # 历史问题: method=platt 下传任意 platt_a/platt_b 输出逐位相同 → 参数为 no-op。
        user_supplied_platt = (
            abs(float(platt_a) - 1.0) > 1e-9 or abs(float(platt_b) - 0.0) > 1e-9
        )
        if workflow_method == "platt" and user_supplied_platt:
            score_basis = (
                raw_scores
                if raw_scores and len(raw_scores) == len(probs)
                else probs
            )
            calibrated = [
                platt_scale(float(score_basis[idx]), a=float(platt_a), b=float(platt_b))
                for idx in range(len(probs))
            ]
            report_method = "platt_fixed_coefficients"
        elif workflow_method in {"platt", "sigmoid", "calibrated_sigmoid", "calibrated_isotonic", "isotonic", "auto"}:
            target_method = (
                "sigmoid"
                if workflow_method in {"platt", "sigmoid", "calibrated_sigmoid", "auto"}
                else "isotonic"
            )
            calibration_result = calibrate_probability_series(
                probs,
                ys,
                raw_scores=raw_scores,
                method=target_method,
            )
            calibrated = list(calibration_result.probabilities)
            report_method = calibration_result.method
        elif workflow_method == "legacy_platt":
            calibrated = [platt_scale(raw_scores[idx] if raw_scores and idx < len(raw_scores) else probs[idx], a=platt_a, b=platt_b) for idx in range(len(probs))]
        elif workflow_method == "legacy_isotonic":
            calibration_table = [(float(i) / max(len(probs) - 1, 1), probs[i]) for i in range(len(probs))]
            calibrated = [isotonic_calibrate(raw_scores[idx] if raw_scores and idx < len(raw_scores) else probs[idx], calibration_table) for idx in range(len(probs))]
        else:
            calibrated = list(probs)

        report = build_calibration_quality_report(
            calibrated,
            ys,
            calibration_method=report_method,
            calibration_version="workflow_v2",
            calibration_backend=calibration_result.backend_used if calibration_result else "builtin_lightweight",
            backend_requested=calibration_result.backend_requested if calibration_result else "raw",
            backend_used=calibration_result.backend_used if calibration_result else "raw",
            fallback_used=bool(calibration_result.fallback_used) if calibration_result else False,
            fallback_reason=calibration_result.fallback_reason if calibration_result else None,
            cv_folds=calibration_result.cv_folds if calibration_result else None,
        )
        interval_examples = [
            estimate_prediction_interval(
                calibrated_probability=probability,
                sample_size=max(20, len(calibrated)),
                coverage_target=coverage_target,
                calibrated=workflow_method != "raw",
            ).to_dict()
            for probability in calibrated[: min(5, len(calibrated))]
        ]
        conformal_result = get_conformal_adapter(prefer_mapie=True).predict_set(
            calibration_scores=calibrated,
            calibration_labels=ys,
            test_scores=calibrated[: min(5, len(calibrated))],
            alpha=max(0.001, min(0.499, 1.0 - float(coverage_target or 0.9))),
            n_classes=max(2, len(set(ys))),
        )
        # P1-3: Build uncertainty report
        uncertainty_payload: dict[str, Any] | None = None
        try:
            from ...services.uncertainty_contract import build_uncertainty_report

            avg_calibrated = sum(calibrated) / len(calibrated) if calibrated else None
            avg_raw = sum(probs) / len(probs) if probs else None
            uncertainty = build_uncertainty_report(
                raw_probability=avg_raw,
                calibrated_probability=avg_calibrated if report_method != "raw" else None,
                calibration_method=report_method,
                sample_size=len(calibrated),
                ece=report.ece,
                brier_score=report.brier_score,
                coverage_target=coverage_target,
                calibration_report=report,
            )
            uncertainty_payload = uncertainty.to_dict()
        except Exception as _swallowed:
            logger.warning("uncertainty report failed: %s: %s", type(_swallowed).__name__, _swallowed)
            pass

        diagnosis_payload: dict[str, Any] = {
            "workflow": "prediction_diagnosis_workflow",
            "method": workflow_method,
            "effective_method": report_method,
            "sample_size": len(calibrated),
            "probabilities": calibrated,
            "labels": ys,
            "label_source": "outcomes" if outcomes is not None else "labels",
            "calibration_report": report.to_dict(),
            "interval_examples": interval_examples,
            "conformal_prediction": conformal_result.to_dict(),
            "recommendations": list(report.notes),
        }
        if uncertainty_payload:
            diagnosis_payload["uncertainty"] = uncertainty_payload

        persisted_artifact_id = await _persist_optional_artifact(
            enabled=bool(persist_artifact),
            artifact_id=output_artifact_id,
            strategy="prediction_diagnosis",
            payload={
                "artifact_type": "prediction_diagnosis",
                "dataset_id": dataset_id,
                "run_id": run_id,
                "payload": diagnosis_payload,
            },
        )
        if persisted_artifact_id:
            diagnosis_payload["artifact_id"] = persisted_artifact_id

        if persisted_artifact_id:
            lineage_ctx.set_artifact(persisted_artifact_id)

        return ok_with_meta(
            diagnosis_payload,
            tool_name="prediction_diagnosis_workflow",
            action=workflow_method,
            started_at=started_at,
            source_chain=source_chain,
            extra_meta={
                "quality": {
                    "status": report.quality_band,
                    "brier_score": report.brier_score,
                    "ece": report.ece,
                    "sample_size": report.sample_size,
                    "conformal_backend_used": conformal_result.backend_used,
                },
                "side_effect": {
                    "level": "stateful" if persisted_artifact_id else "read_only",
                    "target": persisted_artifact_id or "prediction_inputs",
                    "confirmation_required": False,
                    "idempotent": not bool(persisted_artifact_id),
                },
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "degraded": report.quality_band in {"poor", "unknown"} or bool(conformal_result.fallback_used),
            },
        )
    except Exception as exc:
        return fail_with_meta(
            str(exc),
            tool_name="prediction_diagnosis_workflow",
            action=workflow_method,
            started_at=started_at,
            source_chain=source_chain,
            error_code="INTERNAL_ERROR",
            extra_meta={
                "quality": {"status": "failed", "workflow": "prediction_diagnosis_workflow"},
                "side_effect": {"level": "stateful" if persist_artifact or output_artifact_id else "read_only", "target": "prediction_inputs"},
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "degraded": True,
            },
        )

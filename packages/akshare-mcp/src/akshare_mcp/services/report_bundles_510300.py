"""Local report artifact I/O. Does not execute a strategy or fetch any data."""
from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from aiask_quant_core.runtime_paths import project_path, runtime_path
from .research_510300_v3 import load_bundle_summary, required_summary_fields

ROOT_REPORT_MD = "510300沪深300ETF定投回测正式报告.md"
ROOT_REPORT_PDF = "510300沪深300ETF定投回测正式报告_图表版.pdf"


@dataclass(frozen=True)
class BundleArtifacts:
    bundle_dir: Path
    summary_path: Path
    markdown_path: Path
    csv_dir: Path
    latest_json_path: Path
    latest_markdown_path: Path
    latest_pdf_path: Path


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return str(pd.Timestamp(value).date())
    if isinstance(value, np.generic):
        return value.item()
    if dataclass_is_instance(value):
        return asdict(value)
    raise TypeError(f"unsupported type: {type(value)!r}")


def dataclass_is_instance(value: Any) -> bool:
    return hasattr(value, "__dataclass_fields__")


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )


def _report_root() -> Path:
    return runtime_path("reports", "backtests", "510300_v3")


def create_bundle_artifacts(timestamp: str | None = None) -> BundleArtifacts:
    run_id = timestamp or pd.Timestamp.utcnow().strftime("%Y%m%dT%H%M%SZ")
    if not run_id.strip() or run_id in {".", ".."} or Path(run_id).name != run_id:
        raise ValueError("bundle identifier must be a single directory name")
    bundle_dir = project_path(_report_root() / "runs" / run_id, name="research bundle")
    csv_dir = project_path(bundle_dir / "csv", name="research CSV")
    bundle_dir.mkdir(parents=True, exist_ok=True)
    csv_dir.mkdir(parents=True, exist_ok=True)
    return BundleArtifacts(
        bundle_dir=bundle_dir,
        summary_path=bundle_dir / "summary.json",
        markdown_path=bundle_dir / "formal_report.md",
        csv_dir=csv_dir,
        latest_json_path=_report_root() / "latest.json",
        latest_markdown_path=_report_root() / "latest.md",
        latest_pdf_path=_report_root() / "latest.pdf",
    )


def write_bundle(
    *,
    bundle: BundleArtifacts,
    summary: Mapping[str, Any],
    markdown_text: str,
    csv_frames: Mapping[str, pd.DataFrame],
) -> None:
    summary_path = project_path(bundle.summary_path)
    markdown_path = project_path(bundle.markdown_path)
    latest_json = project_path(bundle.latest_json_path)
    latest_markdown = project_path(bundle.latest_markdown_path)
    csv_paths = {name: project_path(bundle.csv_dir / f"{name}.csv") for name in csv_frames}
    csv_inventory = []
    for name, path in csv_paths.items():
        csv_frames[name].to_csv(path, index=False)
        csv_inventory.append(path.name)
    payload = dict(summary)
    payload["artifacts"] = {
        "bundle_dir": str(bundle.bundle_dir),
        "summary_path": str(bundle.summary_path),
        "markdown_path": str(bundle.markdown_path),
        "csv_inventory": csv_inventory,
    }
    _write_json(summary_path, payload)
    markdown_path.write_text(markdown_text, encoding="utf-8")
    latest_json.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(summary_path, latest_json)
    shutil.copy2(markdown_path, latest_markdown)


def validate_bundle_for_promotion(bundle_dir: Path, pdf_path: Path | None = None) -> dict[str, Any]:
    summary = load_bundle_summary(bundle_dir)
    markdown_path = bundle_dir / "formal_report.md"
    csv_dir = bundle_dir / "csv"
    markdown_text = markdown_path.read_text(encoding="utf-8") if markdown_path.exists() else ""
    csv_files = sorted(csv_dir.glob("*.csv"))
    schema_ok = required_summary_fields().issubset(summary.keys())
    csv_ok = bool(csv_files) and all(path.stat().st_size > 0 for path in csv_files)
    pdf_ok = bool(pdf_path and pdf_path.exists() and pdf_path.stat().st_size > 0)
    markdown_ok = summary.get("final_recommendation", {}).get("summary") in markdown_text
    recommendation_gate = bool(summary.get("final_recommendation", {}).get("passed_gate"))
    return {
        "schema_ok": bool(schema_ok),
        "csv_ok": bool(csv_ok),
        "markdown_pdf_consistent": bool(markdown_ok and pdf_ok),
        "recommendation_gate": recommendation_gate,
        "promotion_ready": bool(schema_ok and csv_ok and markdown_ok and pdf_ok and recommendation_gate),
    }


def finalize_bundle_outputs(bundle_dir: Path, pdf_path: Path) -> dict[str, Any]:
    bundle_dir = project_path(bundle_dir, name="research bundle")
    summary_path = project_path(bundle_dir / "summary.json")
    checks = validate_bundle_for_promotion(bundle_dir, pdf_path=pdf_path)
    summary = load_bundle_summary(bundle_dir)
    latest_json = project_path(_report_root() / "latest.json")
    latest_md = project_path(_report_root() / "latest.md")
    latest_pdf = project_path(_report_root() / "latest.pdf")
    applied = False
    if checks["promotion_ready"]:
        promoted_dir = project_path(_report_root() / "promoted")
        promoted_md = project_path(promoted_dir / ROOT_REPORT_MD)
        promoted_pdf = project_path(promoted_dir / ROOT_REPORT_PDF)
        promoted_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundle_dir / "formal_report.md", promoted_md)
        shutil.copy2(pdf_path, promoted_pdf)
        applied = True
    shutil.copy2(bundle_dir / "formal_report.md", latest_md)
    shutil.copy2(pdf_path, latest_pdf)
    summary["promotion"] = {**checks, "applied": applied, "pdf_path": str(pdf_path)}
    _write_json(summary_path, summary)
    shutil.copy2(summary_path, latest_json)
    return summary["promotion"]

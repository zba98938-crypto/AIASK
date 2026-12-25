"""Register the AI-facing MCP workflows and their catalog metadata."""
from __future__ import annotations

from .tool_catalog import build_tool_meta
from .workflows.artifact import ai_workflow_artifact
from .workflows.data_quality import data_quality_workflow
from .workflows.factor_candidate import factor_candidate_workflow
from .workflows.prediction_diagnosis import prediction_diagnosis_workflow
from .workflows.stock_analysis import analyze_stock_workflow
from .workflows.stock_product import analyze_stock_product_workflow
from .workflows.strategy_review import strategy_review_workflow


def register(mcp) -> None:
    mcp.tool(
        title="Analyze Stock Workflow",
        description="AI-facing stock snapshot workflow with profile, kline, financial and decision context.",
        structured_output=True,
        meta=build_tool_meta("analyze_stock_workflow"),
    )(analyze_stock_workflow)
    mcp.tool(
        title="Analyze Stock Product Workflow",
        description="Unified stock deep-analysis workflow with protocolized stages and persisted report artifacts.",
        structured_output=True,
        meta=build_tool_meta("analyze_stock_product_workflow"),
    )(analyze_stock_product_workflow)
    mcp.tool(
        title="Factor Candidate Workflow",
        description="AI-facing factor candidate workflow for generation, validation, registry review and scheduler checks.",
        structured_output=True,
        meta=build_tool_meta("factor_candidate_workflow"),
    )(factor_candidate_workflow)
    mcp.tool(
        title="Strategy Review Workflow",
        description="AI-facing strategy review workflow with lifecycle, runtime and promotion context.",
        structured_output=True,
        meta=build_tool_meta("strategy_review_workflow"),
    )(strategy_review_workflow)
    mcp.tool(
        title="Prediction Diagnosis Workflow",
        description="Diagnose predicted probabilities with calibration, uncertainty and lineage-ready metadata.",
        structured_output=True,
        meta=build_tool_meta("prediction_diagnosis_workflow"),
    )(prediction_diagnosis_workflow)
    mcp.tool(
        title="Data Quality Workflow",
        description="Assess dataset completeness and minimum quality gates with machine-readable diagnostics.",
        structured_output=True,
        meta=build_tool_meta("data_quality_workflow"),
    )(data_quality_workflow)
    mcp.tool()(ai_workflow_artifact)

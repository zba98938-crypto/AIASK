"""Managed AKShare outputs use the selected project even when cwd is elsewhere."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from akshare_mcp.cli import run_daily_market_sync
from akshare_mcp.services import data_sync, report_bundles_510300 as reports
from akshare_mcp.services.market_data_sync import daily, daily_kline_ingest
from akshare_mcp.services.vector_search import VectorSearchEngine
from akshare_mcp.tools.managers.insight_manager import _write_report_artifacts
from akshare_mcp.tools.risk_guard import audit_event


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("AIASK_RUNTIME_HOME", "storage")
    monkeypatch.setattr(data_sync.cache, "cache_dir", str(root / "cache"))
    monkeypatch.delenv("AKSHARE_AUDIT_LOG", raising=False)
    return root


@pytest.mark.parametrize(
    ("override", "expected"), [(None, "storage/logs/risk_audit.jsonl"), ("local/audit.jsonl", "local/audit.jsonl")]
)
def test_risk_audit_defaults_and_overrides_are_project_owned(project, monkeypatch, override, expected):
    if override:
        monkeypatch.setenv("AKSHARE_AUDIT_LOG", override)
    event = audit_event("test", {}, {"success": False})
    assert event and json.loads((project / expected).read_text())["audit_event_id"] == event
    assert not (project.parent / "logs").exists()
    assert not (project.parent / "local").exists()


def test_audit_never_claims_success_for_a_link_leaving_the_project(project, monkeypatch):
    link = project / "log"
    target = project.parent / "external"
    link.symlink_to(target)
    monkeypatch.setenv("AKSHARE_AUDIT_LOG", str(link))
    assert audit_event("test", {}, {"success": True}) is None
    assert not target.exists()


def test_vector_and_dead_letter_paths_are_checked_at_the_write(project, monkeypatch):
    monkeypatch.setenv("VECTOR_SEARCH_CACHE_DIR", "work")
    vector = VectorSearchEngine()
    vector._save_index_cache({})
    cache = project / "work/kline_pattern_index.json"
    assert json.loads(cache.read_text())["vectors"] == {}
    cache.unlink()
    cache.symlink_to(project.parent / "external-index")
    with pytest.raises(ValueError):
        vector._index_cache_path()
    service = data_sync.DataSyncService(dead_letter_dir="failed")
    service._append_dead_letter_record({"symbol": "s"})
    file = project / "failed/kline_save_failures.jsonl"
    assert json.loads(file.read_text()) == {"symbol": "s"}
    file.unlink()
    file.symlink_to(project.parent / "external-dlq")
    service._append_dead_letter_record({"symbol": "s"})
    assert not (project.parent / "external-dlq").exists()
    assert service.get_sync_metrics()["dead_letter"] == 1


def test_daily_evidence_is_confined_and_distinguishes_bad_paths_from_bad_numbers(project, monkeypatch):
    monkeypatch.setenv("FREE_DATA_DAILY_AUDIT_DIR", "evidence")
    output = daily._provider_evidence("fake", "000001", {"amount": 0})
    path = Path(output["path"])
    assert path.parent == project / "evidence/responses"
    assert json.loads(gzip.decompress(path.read_bytes()))["payload"]["amount"] == 0
    (project / "evidence/inputs").symlink_to(project.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        daily_kline_ingest.append_daily_rows(
            project / "missing.sqlite", "000001", {}, audit_dir=project / "evidence"
        )
    assert not (project / "evidence/invalid_inputs").exists()


def test_daily_sync_rejects_status_and_temp_links(project, monkeypatch):
    status = project / "heartbeat.json"
    monkeypatch.setattr(run_daily_market_sync, "STATUS", status)
    external = project.parent / "external"
    status.with_suffix(".json.tmp").symlink_to(external)
    with pytest.raises(ValueError):
        run_daily_market_sync._write_status({"state": "active"})
    assert not external.exists()


def test_report_output_is_not_the_template_or_process_directory(project):
    outputs = _write_report_artifacts("daily", "# test", {"key": 0}, "reports", include_json=True)
    assert {Path(file).parent for file in outputs.values()} == {project / "reports"}
    assert json.loads(Path(outputs["json"]).read_text())["key"] == 0
    with pytest.raises(ValueError):
        _write_report_artifacts("daily", "text", {}, str(project.parent / "external"))
    assert not (project.parent / "external").exists()


def test_archived_summary_preserves_zero_and_missing_values_without_rewriting(project):
    from akshare_mcp.services.research_510300_v3 import load_bundle_summary

    path = project / "summary.json"
    with pytest.raises(FileNotFoundError):
        load_bundle_summary(project)
    original = b'{ "net":0, "missing":null, "extra":[1] }'
    path.write_bytes(original)
    assert load_bundle_summary(project) == {"net": 0, "missing": None, "extra": [1]}
    assert path.read_bytes() == original


def test_strategy_spec_retains_510300_protocol():
    from akshare_mcp.services.strategy_spec.runtime_contracts import _default_research_validation_contract_payload

    contract = _default_research_validation_contract_payload(strategy_type="momentum", target_symbols=["510300"])
    assert contract["research_protocol_source"] == "510300_default"
    assert contract["walk_forward_config"]["train_months"] == 60
    assert contract["admission_thresholds"]["business_admission_gate"]["benchmark_return_multiple_min"] == 2.0


def test_bundle_checks_generated_destinations_before_writing(project):
    root = reports._report_root()
    bundle = reports.create_bundle_artifacts("day1")
    (root / "latest.md").symlink_to(project.parent / "external")
    with pytest.raises(ValueError):
        reports.write_bundle(bundle=bundle, summary={}, markdown_text="text", csv_frames={})
    assert not (project.parent / "external").exists()
    assert not (root / "latest.json").exists()
    assert not bundle.summary_path.exists()


def test_cache_cannot_follow_an_exchanged_directory_on_write_or_clear(project):
    from akshare_mcp.cache import SimpleCache

    cache = SimpleCache(cache_dir="cache")
    cache_dir = project / "cache"
    external = project.parent / "external"
    external.mkdir()
    (external / "unrelated.json").write_text("{}")
    cache_dir.rmdir()
    cache_dir.symlink_to(external, target_is_directory=True)
    cache.set("priority", 123)
    assert cache.get_cache_stats()["write_failures"] == 1
    assert not (external / "priority.json").exists()
    with pytest.raises(ValueError):
        cache.clear()
    assert (external / "unrelated.json").read_text() == "{}"


def test_valid_report_bundle_writes_csv_and_promotes_locally(project, monkeypatch):
    root = reports._report_root()
    monkeypatch.setattr(reports, "validate_bundle_for_promotion", lambda *a, **kw: {"promotion_ready": True})
    bundle = reports.create_bundle_artifacts("example")
    reports.write_bundle(
        bundle=bundle,
        summary={"net": 0},
        markdown_text="report",
        csv_frames={"daily": reports.pd.DataFrame({"net": [0]})},
    )
    assert (bundle.csv_dir / "daily.csv").read_text().splitlines() == ["net", "0"]
    assert bundle.latest_markdown_path.read_text() == "report"
    pdf = bundle.bundle_dir / "test.pdf"
    pdf.write_bytes(b"fixture")
    assert reports.finalize_bundle_outputs(bundle.bundle_dir, pdf)["applied"] is True
    assert (root / "promoted" / reports.ROOT_REPORT_PDF).read_bytes() == b"fixture"
    assert json.loads(bundle.latest_json_path.read_text())["promotion"]["applied"] is True
    (root / "promoted" / reports.ROOT_REPORT_MD).unlink()
    (root / "promoted" / reports.ROOT_REPORT_MD).symlink_to(project.parent / "external")
    with pytest.raises(ValueError):
        reports.finalize_bundle_outputs(bundle.bundle_dir, pdf)
    assert not (project.parent / "external").exists()


def test_contract_reference_uses_project_root_and_refuses_escaping_files(project, monkeypatch, capsys):
    from akshare_mcp.provider_contracts import generate_reference

    monkeypatch.setattr(generate_reference, "build_tool_reference", lambda: ["example"])
    monkeypatch.setattr(generate_reference, "build_provider_capability_reference", lambda: [])
    monkeypatch.setattr(generate_reference, "build_contract_coverage_report", lambda: {})
    assert generate_reference.main(["--kind", "tools", "--output-dir", "generated"]) == 0
    capsys.readouterr()
    file = project / "generated/tools.json"
    assert json.loads(file.read_text()) == ["example"]
    file.unlink()
    file.symlink_to(project.parent / "external")
    with pytest.raises(ValueError):
        generate_reference.main(["--kind", "tools", "--output-dir", "generated"])
    assert not (project.parent / "external").exists()


def test_importing_storage_does_not_choose_a_factory_host():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, "-I", "-c", """
import sys
sys.path[:0] = sys.argv[1:]
from strategy_factory.runtime.default_bootstrap import get_registered_runtime_provider_names
before = get_registered_runtime_provider_names()
import akshare_mcp.storage
assert get_registered_runtime_provider_names() == before
""", *map(str, sorted(root.glob("packages/*/src")))], capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr

"""Small failing examples for the same source checks used by make and CI."""

from __future__ import annotations

import json
from pathlib import Path
import runpy

import pytest


ROOT = Path(__file__).resolve().parents[3]
CHECKER = ROOT / "scripts/diagnostics/check_source_structure.py"


@pytest.fixture(scope="module")
def guard():
    return runpy.run_path(str(CHECKER))


def put(root, filename, text):
    p = root / filename
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def repo(tmp_path):
    edges = {"strategy-factory": [], "akshare-mcp": ["strategy-factory"]}
    put(
        tmp_path,
        "docs/architecture/runtime-boundary.json",
        json.dumps(
            {
                "package_dag": {
                    "order": list(edges),
                    "allowed_edges": edges,
                }
            }
        ),
    )
    for name, deps in edges.items():
        put(tmp_path, f"packages/{name}/pyproject.toml", f'[project]\nname="{name}"\ndependencies={deps!r}\n')
    put(tmp_path, "packages/strategy-factory/src/strategy_factory/__init__.py", "")
    put(tmp_path, "packages/strategy-factory/src/strategy_factory/api/__init__.py", "")
    put(tmp_path, "packages/strategy-factory/src/strategy_factory/domain/__init__.py", "")
    put(tmp_path, "packages/akshare-mcp/src/akshare_mcp/__init__.py", "")
    return tmp_path


def sources(root, path, text):
    return put(root, f"packages/akshare-mcp/src/akshare_mcp/{path}.py", text)


def test_source_policy_in_this_checkout(guard):
    assert guard["check"](ROOT) == []


def test_top_level_cycle_counts_relative_and_conditional_imports_only(guard, repo):
    sources(repo, "a", "from . import b\nfrom strategy_factory.api import facade\n")
    sources(
        repo,
        "b",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n from . import a\ndef lazy():\n from . import a\n",
    )
    assert guard["audit_sources"](repo) == ([], {})
    sources(repo, "b", "try:\n from .c import run\nexcept ImportError:\n pass\n")
    sources(repo, "c", "import akshare_mcp.a as a\n")
    errors, _ = guard["audit_sources"](repo)
    assert any("module cycle" in e and "akshare_mcp.c" in e for e in errors)


def test_declared_and_observed_package_edges_both_gate(guard, repo):
    p = repo / "packages/strategy-factory/pyproject.toml"
    p.write_text(p.read_text().replace("[]", "['akshare-mcp>=1']"))
    put(repo, "packages/strategy-factory/src/strategy_factory/wrong.py", "def load():\n import akshare_mcp\n")
    errors, _ = guard["audit_sources"](repo)
    assert any("manifest" in e and "akshare-mcp" in e for e in errors)
    assert any("wrong.py" in e and "akshare_mcp" in e for e in errors)


@pytest.mark.parametrize(
    ("body", "marker"),
    [
        ("from strategy_factory import domain", "factory API"),
        ("from strategy_factory.contracts.orders import order", "factory API"),
        (
            "def lazy():\n from importlib import import_module as get\n get('strategy_factory.domain')",
            "factory API",
        ),
        ("import importlib as m\nm.import_module('strategy_factory.infrastructure')", "factory API"),
        ("import sys as s\ns.path.insert(0, 'another-checkout')", "source path"),
        ("import sys\nsys.path[:1] = ['other']", "source path"),
        ("from sys import path as paths\npaths.append('..')", "source path"),
        ("import sys\np = sys.path\np.extend(['checkout'])", "source path"),
        ("logger.warning('packages/x/src/old.py:53: swallowed %s', exc)", "log location"),
        ("class StrategyLLMConfig: pass", "single owner"),
        ("class StrategyLLMResponseParseError(ValueError): pass", "single owner"),
        ("class Service:\n def _parse_sse_events(self): pass", "single owner"),
        ("class Service:\n def _append_text_fragments(self): pass", "single owner"),
    ],
)
def test_reject_regression_with_location(guard, repo, body, marker):
    sources(repo, "wrong", body)
    errors, _ = guard["audit_sources"](repo)
    assert any("wrong.py:" in e and marker in e for e in errors), errors


def test_no_growing_or_reusing_reviewed_size_exceptions(guard, repo):
    p = sources(repo, "large", "# fixture\n" * 800 + "def outer():\n" + "    pass\n" * 120)
    errors, observed = guard["audit_sources"](repo)
    assert not errors
    name = p.relative_to(repo).as_posix()
    assert observed == {name: 921, name + "::outer": 121}
    check = guard["review_sizes"]
    assert len(check(observed, {})) == 2
    reviewed = {key: {"lines": count, "reason": "Unchanged baseline"} for key, count in observed.items()}
    assert not check(observed, reviewed)
    assert check({**observed, name: 922}, reviewed)
    assert check({name: 921}, reviewed)
    reviewed[name]["reason"] = ""
    assert check(observed, reviewed)


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("skills/finance/sample/SKILL.md", "See `packages/agent/src/gone.py`"),
        ("skills/finance/sample/SKILL.md", "`uv run pytest packages/agent/tests`"),
        ("skills/finance/sample/SKILL.md", "Run from `desktop/`"),
        ("skills/finance/sample/SKILL.md", "Edit `.codex/skills/aiask-sample`"),
        ("skills/finance/sample/SKILL.md", "Read [contract](references/gone.md)"),
        ("deploy/launchd/plans.plist", "<string>scripts/ops/missing.py</string>"),
        ("deploy/launchd/plans.plist", "<string>-m</string>\n<string>strategy_factory.cli.gone</string>"),
        ("docs/ops/setup.md", 'Run `"$PY" -m strategy_factory.cli.retired`'),
        ("README.md", "[current](docs/ops/no-such-page.md)"),
    ],
)
def test_current_reference_must_resolve(guard, repo, filename, content):
    put(repo, filename, content)
    assert any(filename in e for e in guard["check_references"](repo))


def test_archival_paths_are_evidence_and_never_commands(guard, repo):
    put(repo, "docs/archive/old.md", "[old](gone.md)\n`scripts/retired.py`")
    put(repo, "docs/ops/entrypoint-migration.md", "| `scripts/retired.py` | `scripts/live.py` |")
    put(repo, "scripts/live.py", "")
    put(repo, "docs/ops/live.md", "[implementation](../../scripts/live.py#L1)")
    assert guard["check_references"](repo) == []


def test_recovered_input_uses_live_log_location_and_preserves_exception(caplog):
    from aiask_quant_core.core.validators import StockQuote

    assert StockQuote.convert_volume_to_int("invalid-volume") is None
    (record,) = [r for r in caplog.records if r.name == "aiask_quant_core.core.validators"]
    assert record.args[0] == "ValueError" and isinstance(record.args[1], ValueError)
    assert "invalid-volume" in record.getMessage()
    assert "packages/" not in record.getMessage()
    assert record.module == "validators" and record.funcName == "convert_volume_to_int"
    assert record.filename == "validators.py"
    line = Path(record.pathname).read_text(encoding="utf-8-sig").splitlines()[record.lineno - 1]
    assert "logger.warning" in line


@pytest.mark.parametrize(
    ("body", "marker"),
    [
        ("from sys import path as p\np += ['alt']", "source path"),
        ("import sys\np: list = sys.path\np.append('alt')", "source path"),
        ("import os\nos.environ['PYTHONPATH'] = 'alt'", "source path"),
        ("import importlib\nf = importlib.import_module\nf('strategy_factory.domain.rules')", "factory API"),
        ("import importlib\nimportlib.import_module(name='strategy_factory.internal')", "factory API"),
        ("import importlib\nimportlib.import_module('strategy_factory.' + 'domain')", "factory API"),
        (
            "from importlib import import_module\nimport_module(f'strategy_factory.domain.{kind}')",
            "factory API",
        ),
        ("def _should_retry_with_stream(self, exc): pass", "single owner"),
        ("def _openai_compatible_api_base(base_url): pass", "single owner"),
        ("log.error(msg='worker.py:52: failed')", "log location"),
    ],
)
def test_alternative_import_and_log_spellings(guard, repo, body, marker):
    sources(repo, "more", body)
    errors, _ = guard["audit_sources"](repo)
    assert any("more.py:" in e and marker in e for e in errors), errors


def test_renamed_parser_copy_cannot_bypass_owner_check(guard, repo):
    body = """    items = []
    for line in text.splitlines():
        if line.startswith("data: "):
            items.append(line[6:])
    return items
"""
    sources(repo, "services/llm_protocol", "def _parse_sse_events(text):\n" + body)
    sources(repo, "stream", "def another_name(text):\n" + body)
    errors, _ = guard["audit_sources"](repo)
    assert any("stream.py:" in e and "duplicated protocol" in e for e in errors)


def test_shadowed_alias_does_not_make_a_fresh_list_a_path_injection(guard, repo):
    sources(repo, "local", "import sys\npaths=sys.path\npaths=[]\npaths.append('x')\n")
    assert guard["audit_sources"](repo)[0] == []


def test_script_in_package_root_has_the_same_logging_requirement(guard, repo):
    put(repo, "packages/akshare-mcp/start.py", "log.warning('old.py:52: failed')")
    assert any("start.py:" in e and "log location" in e for e in guard["audit_sources"](repo)[0])


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        (
            "deploy/launchd/example.plist.template",
            "<string>REPLACE_WITH_AIASK_ROOT/scripts/ops/absent.py</string>",
        ),
        ("deploy/monitoring/README.md", "Run `scripts/ops/missing.sh`"),
        ("docs/README.md", "[current](gone.md)"),
        ("skills/finance/sample/references/details.md", "Run `test_gone.py`"),
        ("docs/ops/setup.md", "Run `python -m strategy_factory.domain`"),
        ("docs/ops/setup.md", "Run `python -m strategy_factory.cli.empty`"),
        ("docs/ops/setup.md", "Run `python -m aiask_missing.main`"),
        ("skills/finance/sample/SKILL.md", "Run `python scripts/ops/run.py`"),
    ],
)
def test_reference_variations(guard, repo, filename, content):
    put(repo, "packages/strategy-factory/src/strategy_factory/cli/empty.py", "def main(): pass")
    put(repo, "scripts/ops/run.py", "")
    put(repo, filename, content)
    assert any(filename in e for e in guard["check_references"](repo))


def test_module_reference_accepts_package_runner(guard, repo):
    put(repo, "packages/strategy-factory/src/strategy_factory/domain/__main__.py", "print('ok')\n")
    put(repo, "docs/ops/setup.md", "Run `python -m strategy_factory.domain`")
    assert guard["check_references"](repo) == []


def test_size_exceptions_cannot_hide_a_missing_review(guard):
    for key, count in [("large.py", 1001), ("large.py::work", 201)]:
        rule = {key: {"lines": count, "reason": "Legacy"}}
        assert guard["review_sizes"]({key: count}, rule)
        rule[key]["review"] = "Carry forward old computation as one loop pending numeric replay."
        assert not guard["review_sizes"]({key: count}, rule)


def test_size_register_requires_defined_reviews_and_valid_limits(guard):
    register = {
        "reviews": {"storage": {"reason": "SQLite migrations", "review": "Preserve ordering"}},
        "limits": {"schema.py": {"lines": 1201, "group": "storage"}},
    }
    verify = guard["check_register"]
    assert verify({"schema.py": 1201}, register) == []
    for rule in (
        {"group": "gone", "lines": 1201},
        {"group": "storage", "lines": "1201"},
        {"group": "storage", "lines": 1201, "extra": True},
    ):
        assert verify({"schema.py": 1201}, {**register, "limits": {"schema.py": rule}})
    assert verify({}, register)


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("skills/finance/example/SKILL.md", "Read `packages/akshare-mcp/src/akshare_mcp/gone/`"),
        ("skills/finance/example/SKILL.md", "Use `-m strategy_factory.cli.retired`"),
        ("scripts/testing/README.md", "Run `scripts/testing/retired.py`"),
        ("scripts/diagnostics/README.md", "[script](missing.py)"),
        ("docs/development/setup.md", "Read `docs/ops/now-missing.md`"),
    ],
)
def test_directory_and_command_references(guard, repo, filename, content):
    put(repo, filename, content)
    assert any(filename in e for e in guard["check_references"](repo))


def test_size_group_cannot_override_registered_length(guard):
    malformed = {
        "reviews": {"a": {"reason": "Data", "review": "Fields", "lines": 850}},
        "limits": {"x.py": {"lines": 805, "group": "a"}},
    }
    assert guard["check_register"]({"x.py": 850}, malformed)


def test_same_owner_cannot_redefine_config(guard, repo):
    sources(
        repo, "services/strategy_llm/config", "class StrategyLLMConfig: pass\nclass StrategyLLMConfig: pass\n"
    )
    assert any("single owner" in e for e in guard["audit_sources"](repo)[0])


def test_late_bound_factory_facade_is_an_allowed_dependency(guard, repo):
    sources(repo, "facade", "from strategy_factory import api\nfrom strategy_factory import runtime\n")
    assert guard["audit_sources"](repo)[0] == []


@pytest.mark.parametrize(
    ("body", "marker"),
    [
        ("from importlib import import_module as load\nload('.domain', 'strategy_factory')", "factory API"),
        (
            "import importlib\nimportlib.import_module(name='.domain', package='strategy_factory')",
            "factory API",
        ),
        ("import sys\nadd = sys.path.insert\nadd(0, './packages')", "source path"),
        ("from sys import path as p\nextend = p.extend\nextend(['.'])", "source path"),
        ("import os\nos.environ.update(PYTHONPATH='bad')", "source path"),
        ("import os\nupdate = os.environ.update\nupdate({'PYTHONPATH': 'bad'})", "source path"),
        ("import os\nos.environ.setdefault('PYTHONPATH','bad')", "source path"),
        ("import os\nos.putenv('PYTHONPATH', 'bad')", "source path"),
        ("import os\nos.environ |= {'PYTHONPATH': 'bad'}", "source path"),
    ],
)
def test_bindings_that_affect_runtime_imports(guard, repo, body, marker):
    sources(repo, "caller", body)
    assert any(marker in e for e in guard["audit_sources"](repo)[0])


@pytest.mark.parametrize(
    "call",
    [
        "import_module('.b', __package__)",
        "import_module(name='.b', package=__package__)",
        "import_module('.b', 'akshare_mcp')",
    ],
)
def test_relative_dynamic_initialization_cycle(guard, repo, call):
    sources(repo, "a", "from importlib import import_module\n" + call)
    sources(repo, "b", "from . import a")
    assert any("module cycle" in e for e in guard["audit_sources"](repo)[0])


def test_local_copies_can_be_changed(guard, repo):
    sources(
        repo,
        "sandbox",
        """
import os, sys
paths = sys.path[:]
paths.append('child')
sys.path[1:].clear()
other = os.environ.copy()
other.update(PYTHONPATH="child")
os.environ.update(FOO="bar")
""",
    )
    assert guard["audit_sources"](repo)[0] == []


def test_copy_with_extra_whitespace_still_duplicates_protocol(guard, repo):
    sources(repo, "services/llm_protocol", "def _parse_sse_events(text):\n items = []\n return items or text")
    sources(
        repo, "copy", "def unpack(text):\n items = []\n\n # no semantic difference\n return items or text"
    )
    assert any("duplicated protocol" in e for e in guard["audit_sources"](repo)[0])


@pytest.mark.parametrize(
    "command",
    [
        "bash ./stop_all_factories.sh",
        "python ./scripts/factories/run_strategy_factory.py",
        "node scripts/organize_tdx_quant_docs.mjs",
        "bash stop_all_factories.sh",
        "bash ./scripts/ops/../../stop_all_factories.sh",
        "pwsh -File ./stop.ps1",
        'bash "$PWD/stop_all_factories.sh"',
    ],
)
def test_migrated_commands_cannot_return_to_runbooks(guard, repo, command):
    put(
        repo,
        "packages/strategy-factory/src/strategy_factory/cli/run_strategy_factory.py",
        "if __name__ == '__main__': pass",
    )
    put(
        repo,
        "docs/ops/entrypoint-migration.md",
        """
| `stop_all_factories.sh` | `scripts/ops/factories/stop_all_factories.sh` |
| `scripts/factories/run_strategy_factory.py` | `-m strategy_factory.cli.run_strategy_factory` |
| `scripts/organize_tdx_quant_docs.mjs` | `scripts/data/organize_tdx_quant_docs.mjs` |
| `stop.ps1` | `scripts/ops/stop.ps1` |
""",
    )
    put(repo, "docs/ops/now.md", f"Use `{command}`")
    assert any("now.md" in e for e in guard["check_references"](repo))
    put(repo, "scripts/ops/factories/stop_all_factories.sh", "")
    put(repo, "docs/ops/now.md", 'Use `bash "./scripts/ops/factories/stop_all_factories.sh"`')
    assert guard["check_references"](repo) == []


@pytest.mark.parametrize(
    "token",
    [
        "data_source/tdx_tqcenter.py",
        "_submitter_actions/",
        "strategy_dsl_parts/runtime.py",
        "test_wrong_owner.py",
        "services/missing_file.py",
    ],
)
def test_finance_code_references_must_identify_the_owner(guard, repo, token):
    put(repo, "packages/strategy-factory/tests/test_wrong_owner.py", "")
    put(repo, "skills/finance/example/references/setup.md", f"Use `{token}`")
    assert guard["check_references"](repo)
    put(
        repo,
        "skills/finance/example/references/setup.md",
        "Use `packages/strategy-factory/tests/test_wrong_owner.py`",
    )
    assert guard["check_references"](repo) == []

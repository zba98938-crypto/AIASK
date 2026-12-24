"""The public API must share types with the dependency-free inner contracts."""
from __future__ import annotations

import ast
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path

import pytest


@pytest.mark.parametrize("public,owner", [
    ("contracts", "factory"), ("factory_runs", "factory_runs"), ("dto", "dto"),
])
def test_public_contracts_are_canonical_types(public, owner):
    api = import_module("strategy_factory.api." + public)
    inner = import_module("strategy_factory.contracts." + owner)
    assert set(api.__all__) == set(inner.__all__)
    for name in api.__all__:
        assert getattr(api, name) is getattr(inner, name)


def test_adapter_type_and_legacy_constructors_are_identical():
    from strategy_factory.api import runtime
    from strategy_factory.contracts.adapters import RuntimeAdapters
    from strategy_factory.infrastructure import runtime_adapters

    assert RuntimeAdapters is runtime.RuntimeAdapters is runtime_adapters.RuntimeAdapters
    assert runtime.build_runtime_adapters is runtime.build_mcp_runtime_adapters
    adapters = runtime.build_runtime_adapters(object())
    assert type(adapters) is RuntimeAdapters
    with pytest.raises(RuntimeError, match="missing_provider=autonomy_gateway"):
        adapters.autonomy.generate_factory_candidates


def test_inner_contracts_and_infrastructure_do_not_reenter_public_api():
    root = Path(__file__).resolve().parents[1] / "src" / "strategy_factory"
    violations = []
    for layer in ("contracts", "infrastructure", "application", "runtime"):
        for file in (root / layer).rglob("*.py"):
            package = ".".join(file.parent.relative_to(root.parent).parts)
            for node in ast.walk(ast.parse(file.read_bytes())):
                if isinstance(node, ast.ImportFrom):
                    parent = resolve_name("." * node.level + (node.module or ""), package)
                    targets = [parent, *(parent + "." + name.name for name in node.names)]
                elif isinstance(node, ast.Import):
                    targets = [name.name for name in node.names]
                else:
                    continue
                for target in targets:
                    if not target.startswith("strategy_factory."):
                        continue
                    forbidden = {"api"}
                    if layer == "contracts":
                        forbidden.update({"application", "infrastructure", "runtime"})
                    if target.split(".")[1] in forbidden:
                        violations.append((file.name, node.lineno, target))
    assert not violations, violations

"""Check import identity and real, isolated public package behavior."""

from __future__ import annotations


def test_strategy_contracts_export_their_owners():
    from akshare_mcp.services import strategy_lifecycle_shared, strategy_spec
    from akshare_mcp.services.strategy_lifecycle_shared.closure_review import (
        build_closure_review,
    )
    from akshare_mcp.services.strategy_spec.model import StrategySpec
    from akshare_mcp.tools.managers import strategy_mgr_crud, strategy_mgr_lifecycle
    from akshare_mcp.tools.managers.strategy_mgr_crud.handlers_catalog import (
        handle_list,
    )
    from akshare_mcp.tools.managers.strategy_mgr_lifecycle.handlers import (
        handle_factory_run_once,
    )

    for module, target in [
        (strategy_spec, StrategySpec),
        (strategy_lifecycle_shared, build_closure_review),
        (strategy_mgr_crud, handle_list),
        (strategy_mgr_lifecycle, handle_factory_run_once),
    ]:
        assert getattr(module, target.__name__) is target
        assert target.__name__ in module.__all__
        assert len(module.__all__) == len(set(module.__all__))
        assert all(getattr(module, name) is not None for name in module.__all__)
        assert not hasattr(module, "Any")


def test_local_rules_and_proxy_specs_use_one_template_store():
    from akshare_mcp.services import _strategy_generators_specs as local
    from akshare_mcp.services import strategy_generators as rules
    from akshare_mcp.services import strategy_templates

    assert local.local_template is strategy_templates.local_template
    assert rules.rule_template is strategy_templates.rule_template
    assert local.semantic_contract is rules.semantic_contract is strategy_templates.semantic_contract
    direct = rules.rule_template("momentum")
    fallback = local.local_template("momentum")
    assert direct["trade_plan"] == fallback["trade_plan"]
    assert direct["trade_plan"] is not fallback["trade_plan"]
    assert rules.rule_template("unknown") == local.local_template("unknown") == {}


def test_lifecycle_reporting_and_transitions_share_a_single_state_machine():
    from akshare_mcp.services import strategy_lifecycle_shared as lifecycle
    from akshare_mcp.services.strategy_lifecycle_shared import reporting, state_machine

    for operation in ("validate_transition", "normalize_status_alias", "update_status"):
        implementation = getattr(state_machine, operation)
        assert getattr(reporting, operation) is getattr(lifecycle, operation) is implementation
    assert reporting.validate_transition("published", "archived")
    assert not lifecycle.validate_transition("rejected", "listed")

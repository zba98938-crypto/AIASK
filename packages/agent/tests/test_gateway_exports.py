"""Gateway API exposes its channel types and does not leak implementation imports."""


def test_named_gateway_exports_resolve_to_the_owners():
    from aiask_agent import gateway
    from aiask_agent.gateway.adapters import ADAPTERS, adapter_for
    from aiask_agent.gateway.models import GatewayPlatformStatus
    from aiask_agent.gateway.runtime import GatewayRuntime
    from aiask_agent.gateway.stores import GatewayConfigStore

    assert gateway.GatewayRuntime is GatewayRuntime
    assert gateway.GatewayConfigStore is GatewayConfigStore
    assert gateway.GatewayPlatformStatus is GatewayPlatformStatus
    assert gateway.adapter_for is adapter_for
    assert gateway.ADAPTERS is ADAPTERS
    assert "GatewayRuntime" in gateway.__all__
    assert {name for name in gateway.__all__ if not hasattr(gateway, name)} == set()
    assert not hasattr(gateway, "sqlite3")
    assert not hasattr(gateway, "Any")

import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.testing import FakePrincipal
from assistant.registry import REGISTRY, load_tools


def test_registry_contains_exactly_the_nineteen_read_and_propose_tools():
    load_tools()
    assert set(REGISTRY) == {
        "list_calls", "find_contact", "call_stats", "list_active_calls", "get_call", "get_call_stages",
        "compare_calls", "get_call_logs", "latency_by_stack", "system_health",
        "provider_health", "list_agents", "get_agent", "effective_settings",
        "list_changes", "get_change", "search_knowledge", "propose_agent_create", "propose_agent_update", "propose_setting_change",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [
    "system_health", "provider_health", "effective_settings", "list_agents",
    "get_agent", "list_changes", "get_change", "search_knowledge",
])
async def test_operator_tools_require_config_read_before_validation(name):
    load_tools()
    assert REGISTRY[name].capability == "config.read"
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(FakePrincipal("calls.read"), name, {"unexpected": "fixture"})

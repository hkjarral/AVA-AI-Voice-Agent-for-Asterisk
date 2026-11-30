"""Agent phase 1 engine contract: allowlist version 2 and the agent config defaults."""
from src.config import AppConfig
from src.core import assistant_model

OperatorAssistantConfig = AppConfig.model_fields["operator_assistant"].annotation


def test_engine_allowlist_version_two_names_the_agent_reads():
    assert assistant_model.ASSISTANT_TOOLS_VERSION == 2
    assert {"discover", "ava_read", "query_calls", "search_logs", "query_metrics"} <= assistant_model.READ_TOOLS


def test_operator_assistant_agent_defaults():
    agent = OperatorAssistantConfig().agent
    assert agent.enabled is False
    assert agent.budget.model_dump() == {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000,
                                         "model_wall_s": 1800, "cost_cap": None, "idle_close_minutes": 30}
    custom = OperatorAssistantConfig.model_validate({"agent": {"enabled": True, "budget": {"rounds": 10}}})
    assert custom.agent.enabled and custom.agent.budget.rounds == 10


def test_engine_health_reports_the_tools_version():
    import inspect
    from src import engine
    assert engine._assistant_tools_version() == 2
    assert '"assistant_tools_version": _assistant_tools_version()' in inspect.getsource(engine.Engine._health_handler)

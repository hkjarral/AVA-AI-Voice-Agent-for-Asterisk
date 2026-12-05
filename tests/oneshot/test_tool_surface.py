"""One-shot phase policy is independent of configured Agent hook inventory."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from src.core.models import CallSession
from src.engine import Engine
from src.tools.base import ToolCategory, ToolDefinition, ToolPhase
from src.tools.registry import ToolRegistry


@pytest.mark.asyncio
async def test_selected_agent_and_global_automatic_hooks_never_run():
    engine=Engine.__new__(Engine)
    engine.config=SimpleNamespace(default_provider='local')
    engine.transport_orchestrator=SimpleNamespace(get_context_config=Mock(return_value=SimpleNamespace(
        pre_call_tools=['crm_before'],post_call_tools=['crm_after'])))
    engine._tool_registry_for_session=Mock(side_effect=AssertionError('automatic hook registry must not resolve'))
    session=CallSession(call_id='a'*32,caller_channel_id='a'*32,oneshot_attempt_id='a'*32,context_name='selected')
    assert await engine._execute_pre_call_tools(session.call_id,session)=={}
    assert await engine._execute_post_call_tools(session.call_id,session) is None
    engine._tool_registry_for_session.assert_not_called()
    engine.transport_orchestrator.get_context_config.assert_not_called()


@pytest.mark.asyncio
async def test_registered_http_and_mcp_tools_require_selection_and_in_call_phase(monkeypatch):
    registry=ToolRegistry.isolated()
    for name,phase in [('http_selected',ToolPhase.IN_CALL),('mcp_selected',ToolPhase.IN_CALL),
                       ('http_unselected',ToolPhase.IN_CALL),('agent_post_hook',ToolPhase.POST_CALL)]:
        registry.register_instance(SimpleNamespace(definition=ToolDefinition(name=name,description='Synthetic',category=ToolCategory.BUSINESS,phase=phase)))
    engine=Engine.__new__(Engine)
    engine.config=SimpleNamespace(default_provider='local')
    engine._call_providers={}
    engine.ari_client=SimpleNamespace()
    engine._tool_registry_for_session=Mock(return_value=registry)
    engine._tool_config_for_session=Mock(return_value={})
    engine.session_store=SimpleNamespace()
    session=CallSession(call_id='a'*32,caller_channel_id='a'*32,oneshot_attempt_id='a'*32)
    session.oneshot_tools=['http_selected','mcp_selected','agent_post_hook']
    # A later/global surface contains another tool; the frozen one-shot list wins.
    session.allowed_tools=['http_selected','mcp_selected','http_unselected','agent_post_hook']
    execute=AsyncMock(return_value={'status':'success'})
    monkeypatch.setattr('src.engine.execute_in_call_tool',execute)
    monkeypatch.setattr('src.engine.record_in_call_tool_result',AsyncMock())
    monkeypatch.setattr('src.tools.context.ToolExecutionContext.get_tool_block_response',AsyncMock(return_value=None))
    for name in ['http_selected','mcp_selected']:
        assert (await engine._execute_provider_tool(session.call_id,name,name,{},session))['status']=='success'
    for name in ['http_unselected','agent_post_hook']:
        assert (await engine._execute_provider_tool(session.call_id,name,name,{},session))['status']=='error'
    assert [call.args[3] for call in execute.await_args_list]==['http_selected','mcp_selected']


def test_agent_inline_http_wrappers_are_not_registered_for_one_shot(monkeypatch):
    from src.tools.runtime_config import resolve_agent_tool_config
    engine=Engine.__new__(Engine)
    registry=ToolRegistry.isolated()
    engine._tool_generation=SimpleNamespace(generation_id=1,config_hash='synthetic',registry=registry,
        for_agent=lambda policy:resolve_agent_tool_config({'tools':{}},policy))
    engine._post_call_summary_generator=Mock(return_value=None)
    register=Mock(side_effect=AssertionError('inline Agent HTTP tools must not register'))
    monkeypatch.setattr(ToolRegistry,'initialize_in_call_http_tools_from_config',register)
    session=CallSession(call_id='a'*32,caller_channel_id='a'*32,oneshot_attempt_id='a'*32,oneshot_tool_configs={})
    context=SimpleNamespace(tool_configs={},hangup_policy=None,
        in_call_http_tools={'agent_inline_http':{'enabled':True}})
    engine._resolve_session_tool_runtime(session,context)
    register.assert_not_called()
    assert not session.tool_runtime_registry.has('agent_inline_http')

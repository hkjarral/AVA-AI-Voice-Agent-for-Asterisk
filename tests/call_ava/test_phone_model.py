from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from src.core.call_ava_agent import phone_registry, fixed_context
from src.core.phone_tools import PHONE_TOOLS


@pytest.mark.asyncio
async def test_phone_registry_rejects_ordinary_tools_and_checks_call_binding(caplog):
    peer = SimpleNamespace(tool=AsyncMock(return_value={"status": "healthy"}))
    registry = phone_registry("leg", "private-grant", peer)
    ctx = SimpleNamespace(call_id="leg")
    for name in ("propose_settings", "get_transcript", "outbound_call", "hangup_call", "transfer"):
        assert not registry.is_tool_allowed(name, None)
        assert registry.get(name) is None
    assert "phone_tool_refused" in caplog.text
    assert set(fixed_context().tools) == set(PHONE_TOOLS)
    tool = registry.get("system_health")
    assert await tool.execute({}, ctx) == {"status": "healthy"}
    assert await tool.execute({}, SimpleNamespace(call_id="other")) == {"status": "unavailable"}
    assert await tool.execute({"anything": "untrusted"}, ctx) == {"status": "unavailable"}
    peer.tool.assert_awaited_once_with("system_health", "leg", "private-grant", {})
    peer.tool.return_value = {"status": "healthy", "extra": "private fixture"}
    assert await tool.execute({}, ctx) == {"status": "unavailable"}
    assert "private-grant" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [
    {"type": "elevenlabs_agent"},
    {"type": "grok", "extra_tools": [{"type": "web_search"}]},
])
@pytest.mark.parametrize("inherit", [False, True])
async def test_hosted_actions_are_refused_before_allocating_any_session(provider, inherit):
    from src.core.call_ava_agent import serve_phone

    host = SimpleNamespace(
        agent_store=SimpleNamespace(default_slug=lambda: "fixture"),
        get_context_config=lambda *_: SimpleNamespace(provider="hosted", pipeline=None),
    )
    engine = SimpleNamespace(
        config={"providers": {"hosted": provider}},
        provider_factories={"hosted": lambda: None},
        transport_orchestrator=host,
        ari_client=SimpleNamespace(create_bridge=AsyncMock()),
    )
    with pytest.raises(RuntimeError, match="phone_route_unavailable"):
        await serve_phone(engine, "leg", "grant", None if inherit else {"kind": "provider", "name": "hosted"}, None)
    engine.ari_client.create_bridge.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["provider", "pipeline"])
async def test_granted_session_uses_existing_media_lifecycle_with_only_phone_tools(kind):
    import asyncio
    from unittest.mock import Mock
    from src.core.call_ava_agent import LABEL, METHOD, PROMPT, serve_phone
    from src.core.session_store import SessionStore
    from src.core.call_ava import PhoneCall

    ready = asyncio.Event()
    store = SessionStore()
    state = PhoneCall("leg", asyncio.current_task())
    await store.claim_phone(state)
    peer = SimpleNamespace(tool=AsyncMock(return_value={"available": True, "active_calls": 2}))
    alloc = SimpleNamespace(
        create_bridge=AsyncMock(side_effect=lambda *, bridge_id: bridge_id),
        add_channel_to_bridge=AsyncMock(return_value=True),
    )
    e = SimpleNamespace(
        config=SimpleNamespace(providers={"desk": {"type": "grok"}}, pipelines={"chain": {}}),
        provider_factories={"desk": lambda: None},
        providers={"desk": SimpleNamespace(get_capabilities=lambda: None)},
        ari_client=alloc,
        session_store=store,
        bridges={},
        _assign_session_provider=Mock(),
        _cleanup_call=AsyncMock(),
        transport_orchestrator=SimpleNamespace(resolve_transport=Mock(return_value=SimpleNamespace())),
        _assign_pipeline_to_session=AsyncMock(return_value=True),
    )

    async def save(session, *, new):
        assert new
        await store.upsert_call(session)

    async def media(session):
        assert session.context_name == LABEL and session.routing_method == METHOD
        assert session.provider_overrides["prompt"] == PROMPT
        assert set(t.definition.name for t in session.tool_runtime_registry.get_all()) == set(
            PHONE_TOOLS
        )
        assert session.tool_runtime_registry.get("blind_transfer") is None
        assert await session.tool_runtime_registry.get("list_active_calls").execute(
            {}, SimpleNamespace(call_id="leg")
        ) == {"available": True, "active_calls": 2}
        ready.set()
        return SimpleNamespace(failure_reason=None)

    e._save_session = save
    e._setup_selected_call_media = media
    task = asyncio.create_task(
        serve_phone(
            e,
            "leg",
            "fixture-grant",
            {"kind": kind, "name": "desk" if kind == "provider" else "chain"},
            peer,
        )
    )
    try:
        done, _ = await asyncio.wait(
            [task, asyncio.create_task(ready.wait())], timeout=1, return_when=asyncio.FIRST_COMPLETED
        )
        if task in done:
            await task
        assert ready.is_set()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert state.granted
    e._cleanup_call.assert_awaited_once_with("leg")
    assert e._assign_pipeline_to_session.await_count == (kind == "pipeline")


@pytest.mark.asyncio
async def test_real_provider_adapter_routes_only_the_four_native_schemas(caplog):
    from src.tools.adapters.openai import OpenAIToolAdapter

    peer = SimpleNamespace(tool=AsyncMock(return_value={"status": "healthy"}))
    registry = phone_registry("leg", "private-grant", peer)
    from src.core.models import CallSession
    from src.core.session_store import SessionStore

    owner = CallSession("leg", "leg", routing_method="system_phone")
    owner.tool_runtime_registry = registry
    store = SessionStore()
    await store.upsert_call(owner)
    adapter = OpenAIToolAdapter(registry)
    allowed = list(PHONE_TOOLS)
    assert {item["name"] for item in adapter.get_tools_config(allowed)} == set(allowed)

    async def call(name):
        return await adapter.handle_tool_call_event(
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "function-id",
                    "name": name,
                    "arguments": "{}",
                },
            },
            {
                "call_id": "leg",
                "caller_channel_id": "leg",
                "allowed_tools": allowed,
                "session_store": store,
                "expected_session": owner,
                "ari_client": None,
                "config": {"tools": {}},
            },
        )

    for name in ("propose_settings", "get_transcript", "outbound_call"):
        refused = await call(name)
        assert refused["status"] == "error"
    peer.tool.assert_not_awaited()
    assert sum(r.message == "phone_tool_refused" for r in caplog.records) == 3
    await call("system_health")
    peer.tool.assert_awaited_once_with("system_health", "leg", "private-grant", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("vendor", ["openai_realtime", "grok", "google_live", "deepgram", "local"])
async def test_production_provider_start_binds_isolated_phone_context_before_connect(vendor):
    from unittest.mock import Mock
    from tests.test_engine_provider_failure_v701 import _make_engine, _register_session
    from src.core.call_ava_agent import METHOD, PROMPT

    e = _make_engine("leave_open")
    session = await _register_session(e)
    session.routing_method = METHOD
    session.context_name = "Call AVA"
    session.provider_name = "fixture_alias"
    session.provider_kind = vendor
    e.provider_kinds = {"fixture_alias": vendor}
    session.tool_runtime_registry = phone_registry(session.call_id, "fixture-grant", SimpleNamespace())
    session.tool_runtime_config = {"tools": {}}
    session.provider_overrides = {"prompt": PROMPT}
    e.transport_orchestrator.get_context_config.return_value = fixed_context()
    startup = AsyncMock()
    template = SimpleNamespace(
        config=SimpleNamespace(greeting=None),
        start_session=startup,
        stop_session=AsyncMock(),
        tool_adapter=SimpleNamespace(registry=None),
    )
    e.provider_factories = {"fixture_alias": lambda: template}
    e.providers = {"fixture_alias": template}
    e._play_outbound_voicemail = AsyncMock(return_value=True)
    await e.session_store.upsert_call(session)
    await e._start_provider_session(session.call_id)
    startup.assert_awaited_once()
    sent = startup.await_args.kwargs["context"]
    assert sent["prompt"] == PROMPT and set(sent["tools"]) == set(PHONE_TOOLS)
    assert template.tool_adapter.registry is session.tool_runtime_registry
    assert "fixture-grant" not in repr(sent)
    e.ari_client.hangup_channel.assert_not_awaited()

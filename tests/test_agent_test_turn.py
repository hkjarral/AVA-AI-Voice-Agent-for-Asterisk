import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.config import load_config
from src.core.agent_test_turn import AgentTestTurns, TurnError
from src.core.transport_orchestrator import ContextConfig
from src.pipelines.base import LLMResponse


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-private-key")
    path = tmp_path / "ai-agent.yaml"
    path.write_text("""default_provider: desk
asterisk: {app_name: fixture}
llm: {prompt: 'Help {caller_name}.'}
providers:
  local: {enabled: false}
  desk: {type: openai_realtime, enabled: true, greeting: 'Provider {caller_name}'}
  alt: {type: deepgram, enabled: true, greeting: 'Alternate'}
  openai_llm: {type: openai, enabled: true, chat_model: fixture-chat, api_key: fixture-private-key}
pipelines:
  modular: {stt: local_stt, llm: openai_llm, tts: local_tts}
""")
    cfg = load_config(str(path))
    context = ContextConfig(
        agent_slug="desk_agent",
        provider="desk",
        greeting="Hi {caller_name}",
        tools=["transfer", "calendar", "hangup_call"],
    )
    tools = []
    for name in context.tools:
        definition = SimpleNamespace(
            name=name,
            to_openai_schema=lambda n=name: {
                "type": "function",
                "function": {"name": n, "description": "fixture", "parameters": {"type": "object"}},
            },
        )
        tools.append(
            SimpleNamespace(
                definition=definition, execute=Mock(side_effect=AssertionError("tool executed"))
            )
        )
    registry = Mock()
    registry.get_tools_for_context.return_value = tools
    engine = SimpleNamespace(
        config=cfg,
        transport_orchestrator=SimpleNamespace(
            get_context_config=lambda name, method: context if name == "desk_agent" else None
        ),
        _tool_registry_for_session=lambda s: registry,
        pipeline_orchestrator=Mock(),
        session_store=Mock(spec=[]),
        call_history_store=Mock(spec=[]),
    )
    return engine, context


def request(**updates):
    return {"agent": {"slug": "desk_agent"}, "messages": [], **updates}


@pytest.mark.asyncio
async def test_greeting_uses_real_template_and_route_without_model(engine):
    eng, ctx = engine
    service = AgentTestTurns()
    result = await service.run(eng, request(caller={"name": "Morgan", "number": "1001"}))
    assert result["greeting"] == "Hi Morgan" and result["reply"] == ""
    ctx.greeting = None
    assert (await service.run(eng, request()))["greeting"] == "Provider {caller_name}"
    assert (await service.run(eng, request(route={"selector": "provider", "value": "alt"})))[
        "greeting"
    ] == "Alternate"


@pytest.mark.asyncio
async def test_definitions_followup_and_trace_without_side_effects(engine, monkeypatch):
    eng, ctx = engine
    service = AgentTestTurns()
    asks = []

    async def ask(engine, path, messages, schemas):
        asks.append((deepcopy(messages), list(schemas)))
        if len(asks) == 1:
            return LLMResponse(
                tool_calls=[
                    {"id": "c" + str(i), "name": name, "arguments": {"value": "fixture"}}
                    for i, name in enumerate(ctx.tools)
                ]
            )
        return LLMResponse(text="Test finished")

    monkeypatch.setattr(service, "complete", ask)
    result = await service.run(eng, request(messages=[{"role": "user", "content": "Test tools"}]))
    assert result["reply"] == "Test finished" and "greeting" not in result
    assert [entry["tool"] for entry in result["would_call"]] == ctx.tools
    assert {m["content"] for m in asks[1][0] if m["role"] == "tool"} == {
        "tool not executed in a typed test"
    }
    assert not asks[1][1]
    assert [t["step"] for t in result["trace"]] == ["resolve", "render", "model", "tools"]
    assert sum(t["ms"] for t in result["trace"]) == result["total_ms"]
    for tool in eng._tool_registry_for_session(None).get_tools_for_context.return_value:
        tool.execute.assert_not_called()
    assert not eng.session_store.mock_calls and not eng.call_history_store.mock_calls


@pytest.mark.asyncio
async def test_draft_never_saved_and_only_actual_configured_text_can_answer(engine):
    eng, ctx = engine
    service = AgentTestTurns()
    draft = {
        "draft": {
            "display_name": "Unsaved",
            "engine": "desk",
            "greeting": "Draft {caller_number}",
            "tools": [],
        }
    }
    assert (await service.run(eng, request(agent=draft, caller={"number": "1007"})))[
        "greeting"
    ] == "Draft 1007"
    assert ctx.greeting == "Hi {caller_name}"
    del eng.config.providers["openai_llm"]
    with pytest.raises(TurnError) as failure:
        await service.run(eng, request(messages=[{"role": "user", "content": "Hi"}]))
    assert failure.value.code == "no_text_path" and failure.value.status == 503


@pytest.mark.asyncio
async def test_bounds_timeout_and_credential_suppression(engine, monkeypatch, caplog):
    eng, _ = engine
    service = AgentTestTurns(timeout=0.25)
    chat = request(messages=[{"role": "user", "content": "hello"}])
    with pytest.raises(TurnError):
        await service.run(eng, request(messages=chat["messages"] * 41))
    key = eng.config.providers["openai_llm"]["api_key"]
    messages = AsyncMock(return_value=LLMResponse(text=key))
    monkeypatch.setattr(service, "complete", messages)
    with pytest.raises(TurnError) as failure:
        await service.run(eng, chat)
    assert key not in str(failure.value) and key not in caplog.text
    started = asyncio.Event()

    async def slow(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(service, "complete", slow)
    a = asyncio.create_task(service.run(eng, chat))
    await started.wait()
    b = asyncio.create_task(service.run(eng, chat))
    await asyncio.sleep(0)
    with pytest.raises(TurnError) as busy:
        await service.run(eng, chat)
    assert busy.value.status == 429
    failures = await asyncio.gather(a, b, return_exceptions=True)
    assert all(x.status == 504 for x in failures) and service.in_flight == 0


@pytest.mark.asyncio
async def test_actual_openai_component_sends_declared_tools_and_fixed_result(engine, monkeypatch):
    """Normal adapter generation with a bounded, in-process HTTP receiver."""
    import json
    from src.pipelines.openai import OpenAILLMAdapter
    from src.pipelines.orchestrator import PipelineOrchestrator

    eng, _ = engine
    eng.pipeline_orchestrator = PipelineOrchestrator(eng.config)
    requests = []
    responses = [
        {
            "content": None,
            "tool_calls": [{"id": "t1", "function": {"name": "transfer", "arguments": '{"desk":"help"}'}}],
        },
        {"content": "Simulated handoff acknowledged."},
    ]

    class Reply:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *ignored):
            pass

        @property
        def content(self):
            return self

        async def iter_chunked(self, size):
            yield json.dumps({"choices": [{"message": responses.pop(0)}]}).encode()

    class Receiver:
        closed = False

        def post(self, url, *, json, headers, allow_redirects):
            assert allow_redirects is False and url.endswith("/chat/completions")
            requests.append(deepcopy(json))
            return Reply()

        async def close(self):
            self.closed = True

    async def connect(component):
        component._session = Receiver()

    monkeypatch.setattr(OpenAILLMAdapter, "_ensure_session", connect)
    result = await AgentTestTurns().run(
        eng,
        request(
            caller={"name": "Jordan"},
            route={"selector": "pipeline", "value": "modular"},
            messages=[{"role": "user", "content": "Please try a transfer"}],
        ),
    )
    assert result["would_call"] == [{"tool": "transfer", "arguments": {"desk": "help"}}]
    assert len(requests) == 2
    assert requests[0]["model"] == result["engine"]["model"] == "fixture-chat"
    assert requests[0]["messages"][0] == {"role": "system", "content": "Help Jordan."}
    assert set(t["function"]["name"] for t in requests[0]["tools"]) == {
        "transfer",
        "calendar",
        "hangup_call",
    }
    assert requests[1]["messages"][-1] == {
        "role": "tool",
        "tool_call_id": "t1",
        "content": "tool not executed in a typed test",
    }
    assert not requests[1].get("tools")


@pytest.mark.asyncio
async def test_runtime_state_and_explicit_standin(engine, tmp_path, monkeypatch):
    import sqlite3
    from src.core.call_history import CallHistoryStore
    from src.core.session_store import SessionStore

    eng, _ = engine
    eng.session_store = SessionStore()
    history = tmp_path / "history.db"
    eng.call_history_store = CallHistoryStore(str(history))
    eng.config.operator_assistant = {"enabled": True, "provider": "openai_llm"}
    model = AsyncMock(return_value=LLMResponse(text="Simulated response."))
    monkeypatch.setattr(AgentTestTurns, "complete", model)
    result = await AgentTestTurns().run(
        eng,
        request(
            route={"selector": "provider", "value": "alt"}, messages=[{"role": "user", "content": "Test"}]
        ),
    )
    assert result["engine"] == {"provider": "openai_llm", "model": "fixture-chat", "mode": "stand_in"}
    assert "stand-in" in result["notes"][0]
    assert await eng.session_store.get_all_sessions() == []
    with sqlite3.connect(history) as db:
        assert db.execute("SELECT COUNT(*) FROM call_records").fetchone() == (0,)


@pytest.mark.asyncio
async def test_request_body_slots_disconnect_and_release(engine, monkeypatch):
    import json

    eng, _ = engine
    service = AgentTestTurns(timeout=1)

    raw_body = json.dumps(request(messages=[{"role": "user", "content": "Hello"}])).encode()

    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def delayed(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(service, "complete", delayed)
    transport = Mock()
    transport.is_closing.return_value = False
    req = SimpleNamespace(
        content_type="application/json",
        content_length=None,
        transport=transport,
    )
    op = asyncio.create_task(service.handle(eng, req, raw_body))
    await started.wait()
    transport.is_closing.return_value = True
    response = await op
    assert response.status == 499 and cleaned.is_set() and service.in_flight == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["google", "telnyx"])
async def test_native_http_adapters_keep_history_and_use_native_tool_protocol(engine, kind):
    import json
    from src.config import GoogleProviderConfig, TelnyxLLMProviderConfig
    from src.core.agent_test_adapters import generate
    from src.core.agent_test_turn import ModelPath
    from src.pipelines.google import GoogleLLMAdapter
    from src.pipelines.telnyx import TelnyxLLMAdapter

    eng, _ = engine
    requests = []
    docs = (
        [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "functionCall": {"name": "calendar", "args": {"item": "museum"}},
                                    "thoughtSignature": "synthetic-signature",
                                }
                            ]
                        }
                    }
                ]
            },
            {"candidates": [{"content": {"parts": [{"text": "Acknowledged."}]}}]},
        ]
        if kind == "google"
        else [
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {"id": "a", "function": {"name": "calendar", "arguments": "{}"}}
                            ],
                        }
                    }
                ]
            },
            {"choices": [{"message": {"content": "Acknowledged."}}]},
        ]
    )

    class Receiver:
        closed = False

        async def close(self):
            self.closed = True

        def post(self, url, **options):
            assert options["allow_redirects"] is False
            requests.append(options["json"])
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *ignored):
            pass

        status = 200

        @property
        def content(self):
            return self

        async def iter_chunked(self, size):
            yield json.dumps(docs.pop(0)).encode()

    def build(key, options):
        if kind == "google":
            defaults = GoogleProviderConfig(api_key="fixture-google")
            return GoogleLLMAdapter(key, eng.config, defaults, options, session_factory=Receiver)
        defaults = TelnyxLLMProviderConfig(api_key="fixture-telnyx")
        return TelnyxLLMAdapter(key, eng.config, defaults, options, session_factory=Receiver)

    eng.pipeline_orchestrator._build_component.side_effect = build
    path = ModelPath(kind + "_llm", "fixture-model", kind, "native_text", {})
    history = [
        {"role": "system", "content": "Rendered prompt."},
        {"role": "user", "content": "Find the museum event."},
    ]
    schema = {
        "calendar": {
            "type": "function",
            "function": {"name": "calendar", "description": "Fixture", "parameters": {"type": "object"}},
        }
    }
    first = await generate(eng, path, history, schema)
    c = first.tool_calls[0]
    history.extend(
        [
            {
                "role": "assistant",
                "content": None,
                **first.metadata,
                "tool_calls": [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": c["id"], "content": "tool not executed in a typed test"},
        ]
    )
    final = await generate(eng, path, history, {})
    assert final.text == "Acknowledged."
    if kind == "google":
        assert requests[0]["systemInstruction"]["parts"][0]["text"] == "Rendered prompt."
        assert requests[0]["tools"][0]["functionDeclarations"][0]["name"] == "calendar"
        assert requests[1]["contents"][1]["parts"][0]["thoughtSignature"] == "synthetic-signature"
        assert (
            requests[1]["contents"][-1]["parts"][0]["functionResponse"]["response"]["result"]
            == "tool not executed in a typed test"
        )
    else:
        assert requests[0]["tools"][0]["function"]["name"] == "calendar" and "max_tokens" not in requests[0]
        assert requests[1]["messages"][-1]["role"] == "tool"


@pytest.mark.asyncio
async def test_local_native_route_synchronizes_persona_before_text_and_tool_interpretation(
    engine, monkeypatch
):
    import json
    from src.core.agent_test_adapters import generate
    from src.core.agent_test_turn import ModelPath
    from src.pipelines.local import LocalLLMAdapter

    eng, _ = engine
    delivered = []

    class Socket:
        async def send(self, data):
            delivered.append(json.loads(data))

        async def recv(self):
            req = delivered[-1]
            if req["type"] == "switch_model":
                response = {"type": "switch_response", "status": "success", "request_id": req["request_id"]}
            elif req["type"] == "llm_request":
                response = {"type": "llm_response", "text": "Use calendar."}
            else:
                response = {
                    "type": "llm_tool_response",
                    "text": "",
                    "tool_calls": [{"name": "calendar", "arguments": {}}],
                }
            return json.dumps(response)

    def build(key, options):
        from src.config import LocalProviderConfig

        return LocalLLMAdapter(key, eng.config, LocalProviderConfig(), options)

    monkeypatch.setattr(
        LocalLLMAdapter, "_ensure_session", AsyncMock(return_value=SimpleNamespace(websocket=Socket()))
    )
    eng.pipeline_orchestrator._build_component.side_effect = build
    schema = {
        "calendar": {"type": "function", "function": {"name": "calendar", "parameters": {"type": "object"}}}
    }
    answer = await generate(
        eng,
        ModelPath("local_llm", "Local AI server", "local", "native_text", {}),
        [{"role": "system", "content": "Address Mira."}, {"role": "user", "content": "Try the calendar"}],
        schema,
    )
    assert [r["type"] for r in delivered] == ["switch_model", "llm_request", "llm_tool_request"]
    assert delivered[0]["scope"] == "session" and delivered[0]["llm_config"] == {
        "system_prompt": "Address Mira."
    }
    assert delivered[2]["allowed_tools"] == ["calendar"] and answer.tool_calls[0]["name"] == "calendar"


@pytest.mark.asyncio
async def test_new_draft_with_empty_text_matches_new_agent_inheritance(engine):
    eng, _ = engine
    preview = await AgentTestTurns().run(
        eng,
        request(
            agent={"draft": {"display_name": "New desk", "engine": "desk", "greeting": "", "prompt": ""}}
        ),
    )
    assert preview["greeting"] == "Provider {caller_name}"


@pytest.mark.asyncio
@pytest.mark.parametrize("messages", [[], [{"role":"user", "content":"Synthetic request"}]])
async def test_draft_component_cannot_fall_back_to_the_default_agent(engine, monkeypatch, messages):
    eng, _ = engine
    service = AgentTestTurns()
    completion = AsyncMock()
    monkeypatch.setattr(service, "complete", completion)
    with pytest.raises(TurnError) as failure:
        await service.run(eng, request(agent={"draft":{"display_name":"Draft", "engine":"openai_llm"}},
                                       messages=messages))
    assert failure.value.code == "invalid_request"
    completion.assert_not_awaited()


@pytest.mark.asyncio
async def test_elevenlabs_hosted_agent_uses_only_opted_in_standin_or_refuses(engine, monkeypatch):
    eng, _ = engine
    eng.config.providers['hosted'] = {'type':'elevenlabs_agent', 'enabled':True}
    req = request(route={'selector':'provider','value':'hosted'}, messages=[{'role':'user','content':'Test'}])
    model = AsyncMock(return_value=LLMResponse(text='Simulated response.'))
    monkeypatch.setattr(AgentTestTurns, 'complete', model)
    with pytest.raises(TurnError) as error:
        await AgentTestTurns().run(eng,req)
    assert error.value.code == 'no_text_path'
    model.assert_not_awaited()
    eng.config.operator_assistant = {'enabled':True,'provider':'openai_llm'}
    result = await AgentTestTurns().run(eng,req)
    assert result['engine']['mode'] == 'stand_in'
    assert model.await_args.args[1].provider == 'openai_llm'


@pytest.mark.parametrize("rounds", [2, 3])
def test_google_results_bind_to_their_own_round_including_parallel_calls(rounds):
    from src.core.agent_test_adapters import _google_contents

    messages = [{"role": "user", "content": "An invented lookup."}]
    for turn in range(rounds):
        calls = [{"id": f"{turn}-{n}", "function": {"name": f"lookup_{turn}_{n}"}} for n in range(2)]
        parts = [{"functionCall": {"name": c["function"]["name"], "args": {}},
                  "thoughtSignature": f"fixture-{c['id']}"} for c in calls]
        messages.append({"role": "assistant", "content": None, "tool_calls": calls, "_google_parts": parts})
        for c in reversed(calls):
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": c["id"]})
    converted = _google_contents(messages)
    assert len(converted) == 1 + rounds * 2
    for turn in range(rounds):
        assert converted[2*turn+1]["parts"][0]["thoughtSignature"] == f"fixture-{turn}-0"
        results = [p["functionResponse"] for p in converted[2*turn+2]["parts"]]
        assert [(r["name"], r["response"]["result"]) for r in results] == [
            (f"lookup_{turn}_{n}", f"{turn}-{n}") for n in (1, 0)]

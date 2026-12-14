import asyncio
import hashlib
import hmac
import json
import secrets
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientSession, web
import pytest

from src.core.assistant_model import AssistantModel, select_provider
from src.core.admin_request_auth import AdminRequestVerifier, signature_input, signed_timestamp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from src.engine import Engine
from src.pipelines.openai import OpenAILLMAdapter
from src.config import OpenAIProviderConfig


SCHEMA = {"type": "function", "function": {"name": "get_call", "description": "Look up a call",
           "parameters": {"type": "object", "properties": {"call_id": {"type": "string"}}}}}
BODY = {"messages": [{"role": "system", "content": "Operator task"}, {"role": "user", "content": "A call"}],
        "tools": [SCHEMA], "max_tokens": 42}


_fixture_key = Ed25519PrivateKey.generate()


@pytest.fixture(autouse=True)
def pair_fixture_engines(tmp_path, monkeypatch):
    path = tmp_path / "admin.pub"
    path.write_bytes(_fixture_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    monkeypatch.setattr("src.core.admin_request_auth.AdminRequestVerifier", lambda: AdminRequestVerifier(path))


def signed_headers(data):
    timestamp, nonce = signed_timestamp(), secrets.token_hex(16)
    message = signature_input("POST", "/assistant/complete", data, timestamp, nonce)
    return {"X-AVA-Content-SHA256":hashlib.sha256(data).hexdigest(), "X-AVA-Timestamp":timestamp, "X-AVA-Nonce":nonce,
            "X-AVA-Signature":_fixture_key.sign(message).hex(), "Content-Type":"application/json"}


def request(payload=BODY, peer="127.0.0.1", token=None):
    data = json.dumps(payload).encode()
    async def chunks(_):
        yield data
    return SimpleNamespace(method='POST', raw_path='/assistant/complete', content_type='application/json', content_length=len(data),
                           content=SimpleNamespace(iter_chunked=chunks),
                           transport=Mock(get_extra_info=Mock(return_value=(peer, 123)), is_closing=Mock(return_value=False)),
                           headers={"Authorization": "Bearer " + token} if token else signed_headers(data))


def engine(providers=None):
    result = Engine.__new__(Engine)
    from src.core import admin_request_auth
    result._admin_request_verifier = admin_request_auth.AdminRequestVerifier()
    result.config = SimpleNamespace(providers=providers or {}, pipelines={}, llm=SimpleNamespace(prompt="private call persona"))
    result.config.operator_assistant = {"enabled": True, "provider": next(iter(providers or {"native_llm":None}))}
    result._assistant_model = AssistantModel()
    result.pipeline_orchestrator = Mock()
    return result


def provider(url, model="local-model"):
    return dict(type="openai", enabled=True, api_key="fixture-secret-key", chat_base_url=url, chat_model=model,
                capabilities=["llm"])


def test_explicit_tool_capable_modular_provider_order():
    hosted = provider('https://api.openai.com/v1', 'gpt-6-luna')
    native = provider('http://127.0.0.1:9999/v1')
    cfg = SimpleNamespace(providers={'openai_llm': hosted, 'native_llm': native,
        'ollama_llm': {'type':'ollama','model':'llama3.2','base_url':'http://localhost:11434','enabled':True},
        'openai_realtime': {'api_key':'fake','type':'openai_realtime'}})
    assert select_provider(cfg).provider == 'native_llm'
    native['enabled'] = False
    assert select_provider(cfg).provider == 'ollama_llm'
    cfg.providers['ollama_llm']['tools_enabled'] = False
    assert select_provider(cfg).provider == 'openai_llm'
    hosted['chat_model'] = 'gpt-6.2-astra'
    assert select_provider(cfg) is None


@pytest.mark.asyncio
async def test_unauthorized_or_unconfigured_endpoint(monkeypatch):
    app = engine()
    monkeypatch.setenv('HEALTH_API_TOKEN','fixture-health-token')
    assert (await app._assistant_complete_handler(request(peer='192.0.2.21'))).status == 401
    response = await app._assistant_complete_handler(request(peer='192.0.2.21',token='fixture-health-token'))
    assert response.status == 401
    response = await app._assistant_complete_handler(request())
    assert response.status == 503 and json.loads(response.text) == {'error':'no_capable_provider'}


@pytest.mark.asyncio
async def test_jobs_have_independent_capacity_and_cancel_on_timeout():
    app = engine()
    app._assistant_model.timeout = .15
    both = asyncio.Event()
    cancelled = []
    async def slow(*_):
        if app._assistant_model.in_flight == 2:
            both.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)
    app._assistant_model.complete = slow
    jobs = [asyncio.create_task(app._assistant_complete_handler(request())) for _ in range(2)]
    await asyncio.wait_for(both.wait(), 1)
    busy = await app._assistant_complete_handler(request())
    assert busy.status == 429 and json.loads(busy.text) == {'error':'busy'}
    for result in await asyncio.gather(*jobs):
        assert result.status == 504 and json.loads(result.text) == {'error':'timeout'}
    assert len(cancelled) == 2 and app._assistant_model.in_flight == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'max_tokens':2001}, {'max_tokens':True}, {'messages':[]},
    {'tools':[{'type':'function','function':{'name':'transfer','parameters':{'type':'object'}}}]},
    {'messages':[{'role':'user','content':'X' * 140000}]},
    {'url':'https://another.invalid'},
])
async def test_reject_unbounded_or_live_call_options(changes):
    app = engine()
    app._assistant_model.complete = AsyncMock()
    response = await app._assistant_complete_handler(request({**BODY, **changes}))
    assert response.status in (400, 413)
    app._assistant_model.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_health_route_uses_isolated_text_adapter_and_keeps_credentials_private(monkeypatch, caplog):
    payloads = []
    mode = 'ok'
    async def models(_):
        return web.json_response({'data':[{'id':'local-model'}]})
    async def completion(req):
        assert req.headers['Authorization'] == 'Bearer fixture-secret-key'
        payloads.append(await req.json())
        if mode == 'error':
            return web.Response(status=403, text='fixture-secret-key')
        if mode == 'echo':
            return web.json_response({'choices':[{'message':{'content':'fixture-secret-key'}}]})
        return web.json_response({'choices':[{'message':{'content':None,'tool_calls':[
            {'id':'call-1','type':'function','function':{'name':'get_call','arguments':'{"call_id":"fixture"}'}}]}}]})
    remote = web.Application()
    remote.router.add_get('/v1/models', models)
    remote.router.add_post('/v1/chat/completions', completion)
    fixture = web.AppRunner(remote)
    await fixture.setup()
    app = engine()
    try:
        await web.TCPSite(fixture, '127.0.0.1', 0).start()
        url = 'http://127.0.0.1:%d/v1' % fixture.addresses[0][1]
        raw = provider(url)
        app.config.providers['native_llm'] = raw
        defaults = OpenAIProviderConfig(**raw)
        app.pipeline_orchestrator._build_component.side_effect = lambda key, options: OpenAILLMAdapter(
            key, app.config, defaults, options)
        monkeypatch.setenv('HEALTH_BIND_HOST','127.0.0.1')
        monkeypatch.setenv('HEALTH_BIND_PORT','0')
        await app._start_health_server()
        endpoint = 'http://127.0.0.1:%d/assistant/complete' % app._health_runner.addresses[0][1]
        async with ClientSession() as client:
            async with client.post(endpoint, data=json.dumps(BODY).encode(), headers=signed_headers(json.dumps(BODY).encode())) as response:
                assert response.status == 200
                doc = await response.json()
            assert doc == {'provider':'native_llm','model':'local-model','message':{'role':'assistant','content':None,
                         'tool_calls':[{'id':'call-1','name':'get_call','arguments':{'call_id':'fixture'}}]}}
            assert payloads[0]['tools'] == [SCHEMA] and payloads[0]['messages'] == BODY['messages']
            assert payloads[0]['max_tokens'] == 42
            for mode in ('echo','error'):
                async with client.post(endpoint, data=json.dumps(BODY).encode(), headers=signed_headers(json.dumps(BODY).encode())) as response:
                    assert response.status == 502 and response.headers['X-AVA-Delivery'] == 'confirmed'
                    assert 'fixture-secret-key' not in await response.text()
            assert 'fixture-secret-key' not in caplog.text
    finally:
        if getattr(app, '_health_runner', None):
            await app._health_runner.cleanup()
        await fixture.cleanup()


@pytest.mark.asyncio
async def test_chosen_ollama_replays_assistant_tool_history_without_probing_other_models(monkeypatch):
    from src.pipelines.ollama import OllamaLLMAdapter
    app = engine({'native_llm': provider('http://127.0.0.1:8080/v1'),
                  'ollama_llm': {'type':'ollama','base_url':'http://localhost:11434','model':'llama3.2'}})
    class Response:
        status = 200
        def __init__(self, doc):
            self.content = request(doc).content
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            return None
    remote = Mock()
    remote.closed = False
    remote.close = AsyncMock()
    app.config.operator_assistant['provider'] = 'ollama_llm'
    remote.get.side_effect = [Response({'models':[{'name':'llama3.2:latest'}]})]
    remote.post.return_value = Response({'message':{'content':'Observed.'}})
    monkeypatch.setattr('aiohttp.ClientSession', lambda: remote)
    def build(key, options):
        if key == 'native_llm':
            return OpenAILLMAdapter(key, app.config, OpenAIProviderConfig(**app.config.providers[key]), options)
        return OllamaLLMAdapter(app.config, {**app.config.providers[key], **options})
    app.pipeline_orchestrator._build_component.side_effect = build
    body = dict(BODY, messages=BODY['messages'] + [
        {'role':'assistant','content':None,'tool_calls':[{'id':'call-1','name':'get_call','arguments':{'call_id':'A'}}]},
        {'role':'tool','tool_call_id':'call-1','content':'Result'}])
    result = await app._assistant_complete_handler(request(body))
    assert result.status == 200 and json.loads(result.text)['provider'] == 'ollama_llm'
    assert remote.post.call_count == 1 and remote.close.await_count == 1
    payload = remote.post.call_args.kwargs['json']
    assert payload['messages'][-1] == {'role':'tool','tool_name':'get_call','content':'Result'}
    assert payload['messages'][-2]['tool_calls'][0]['function']['arguments'] == {'call_id':'A'}
    assert payload['options']['num_predict'] == 42 and payload['tools'] == [SCHEMA]


@pytest.mark.asyncio
async def test_minimax_uses_supplied_schema_and_strips_thinking(monkeypatch):
    from src.config import MiniMaxLLMProviderConfig
    from src.pipelines.minimax import MiniMaxLLMAdapter
    raw = dict(type='minimax', api_key='fixture-minimax-secret', chat_model='MiniMax-M3',
               chat_base_url='https://fixture.invalid/v1')
    app = engine({'minimax_llm':raw})
    component = MiniMaxLLMAdapter('minimax_llm', app.config, MiniMaxLLMProviderConfig(**raw), {})
    app.pipeline_orchestrator._build_component.return_value = component
    remote = Mock()
    remote.closed = False
    remote.close = AsyncMock()
    catalog = AsyncMock()
    catalog.status = 200
    catalog.content = request({'data':[{'id':'MiniMax-M3'}]}).content
    catalog.__aenter__.return_value = catalog
    remote.get.return_value = catalog
    completion = AsyncMock()
    completion.status = 200
    completion.content = request({'choices':[{'message':{'content':'<think>Private reasoning</think>Observed.'}}]}).content
    completion.__aenter__.return_value = completion
    remote.post.return_value = completion
    component._session = remote
    result = await app._assistant_complete_handler(request())
    assert result.status == 200 and json.loads(result.text)['message']['content'] == 'Observed.'
    assert remote.post.call_args.kwargs['json']['tools'] == [SCHEMA]
    assert remote.post.call_args.kwargs['json']['max_tokens'] == 42


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["unchanged", "disabled", "model", "endpoint", "unavailable", "restart"])
async def test_pinned_conversation_never_probes_or_exports_to_a_different_target(change):
    from src.core.assistant_model import AssistantModel

    settings = provider("http://127.0.0.1:9999/v1")
    app = engine({"local_llm": settings, "hosted_llm": provider("https://synthetic.invalid/v1")})
    # This fixture produces a valid digest containing the literal digits 9999.
    binding_key = (888).to_bytes(32, "big")
    app._assistant_model._binding_key = binding_key
    constructed, sent = [], []
    status = 200

    def response(data, http_status):
        reply = AsyncMock(status=http_status)
        reply.content = request(data).content
        reply.__aenter__.return_value = reply
        return reply

    def build(name, options):
        constructed.append(name)
        adapter = OpenAILLMAdapter(name, app.config, OpenAIProviderConfig(**settings), options)
        session = Mock(closed=False)
        session.close = AsyncMock()
        session.get.side_effect = lambda *_a, **_kw: response({"data": [{"id":"local-model"}]}, status)
        def send(url, **kwargs):
            sent.append((name,url,kwargs["json"]["messages"]))
            return response({"choices":[{"message":{"content":"Observed"}}]}, 200)
        session.post.side_effect = send
        adapter._session = session
        return adapter

    app.pipeline_orchestrator._build_component.side_effect = build
    first = await app._assistant_complete_handler(request({**BODY, "model_binding":"auto"}))
    assert first.status == 200
    binding = json.loads(first.text)["model_binding"]
    # Short decimal strings (even the port) can occur in an opaque hex digest.
    identity = b'["local_llm","local-model","openai","http://127.0.0.1:9999/v1"]'
    assert binding == hmac.digest(binding_key, identity, "sha256").hex()
    assert settings["chat_base_url"] not in first.text
    constructed.clear()
    sent.clear()
    if change == "disabled":
        settings["enabled"] = False
    elif change == "model":
        settings["chat_model"] = "new-model"
    elif change == "endpoint":
        settings["chat_base_url"] = "https://replacement.invalid/v1"
    elif change == "unavailable":
        status = 503
    elif change == "restart":
        app._assistant_model = AssistantModel()
    second = await app._assistant_complete_handler(request({
        **BODY, "model_binding": binding, "messages":[{"role":"user","content":"Synthetic private tool result"}],
    }))
    if change == "unchanged":
        assert second.status == 200
        assert json.loads(second.text)["model_binding"] == binding
        assert len(sent) == 1 and sent[0][0] == "local_llm"
    else:
        assert second.status == 503
        assert not sent
        assert constructed == (["local_llm"] if change == "unavailable" else [])


@pytest.mark.asyncio
async def test_peer_disconnect_releases_engine_capacity_and_cancels_provider():
    started, stopped = asyncio.Event(), asyncio.Event()
    app = engine()
    async def complete(*_):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()
    app._assistant_model.complete = complete
    req = request()
    req.transport.is_closing.return_value = False
    task = asyncio.create_task(app._assistant_complete_handler(req))
    try:
        await asyncio.wait_for(started.wait(), 1)
        req.transport.is_closing.return_value = True
        await asyncio.wait_for(stopped.wait(), 1)
        response = await task
        assert response.status == 499
        assert app._assistant_model.in_flight == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_real_loopback_disconnect_cancels_only_its_request(monkeypatch):
    from src.core.assistant_providers import ProviderChoice
    from src.pipelines.base import LLMResponse

    app = engine()
    started = [asyncio.Event(), asyncio.Event()]
    finished = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()
    sequence = iter((0, 1))
    async def complete(*_):
        index = next(sequence)
        started[index].set()
        try:
            await release.wait()
            return ProviderChoice("fixture", "local", "ollama", "http://localhost"), LLMResponse(text="done")
        finally:
            finished[index].set()
    app._assistant_model.complete = complete
    monkeypatch.setenv("HEALTH_BIND_HOST","127.0.0.1")
    monkeypatch.setenv("HEALTH_BIND_PORT","0")
    await app._start_health_server()
    url = f"http://127.0.0.1:{app._health_runner.addresses[0][1]}/assistant/complete"
    jobs = []
    try:
        async with ClientSession() as client:
            for event in started:
                jobs.append(asyncio.create_task(client.post(url, data=json.dumps(BODY).encode(), headers=signed_headers(json.dumps(BODY).encode()))))
                await asyncio.wait_for(event.wait(),2)
            jobs[0].cancel()
            await asyncio.gather(jobs[0],return_exceptions=True)
            await asyncio.wait_for(finished[0].wait(),2)
            assert not finished[1].is_set()
            release.set()
            async with await jobs[1] as response:
                assert response.status == 200
                assert (await response.json())["message"]["content"] == "done"
            assert app._assistant_model.in_flight == 0
    finally:
        release.set()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)
        await app._health_runner.cleanup()


def test_health_bearer_check_uses_constant_time_comparison(monkeypatch):
    import hmac
    compare = Mock(wraps=hmac.compare_digest)
    monkeypatch.setattr(hmac, "compare_digest", compare)
    monkeypatch.setenv("HEALTH_API_TOKEN", "synthetic-token")
    assert engine()._is_request_authorized(request(peer="192.0.2.4", token="synthetic-token"))
    assert not engine()._is_request_authorized(request(peer="192.0.2.4", token="other"))
    assert compare.call_count == 2


@pytest.mark.asyncio
async def test_assistant_requires_opt_in_and_only_the_named_provider(monkeypatch):
    raw = provider("https://fixture.invalid/v1", "fixture")
    app = engine({"first_llm":raw, "second_llm":raw})
    for policy, requested in ((None,"first_llm"), ({"enabled":False,"provider":"first_llm"},"first_llm"),
                              ({"enabled":True,"provider":"second_llm"}, "first_llm")):
        app.config.operator_assistant = policy
        reply = await app._assistant_complete_handler(request({**BODY,"provider":requested}))
        assert reply.status == 503
        app.pipeline_orchestrator._build_component.assert_not_called()


@pytest.mark.asyncio
async def test_qualified_request_rejects_a_different_endpoint_before_any_adapter_io():
    from src.core.assistant_providers import qualification_id
    app = engine({"native_llm": provider("https://other.invalid/v1")})
    expected = qualification_id("openai", "https://expected.invalid/v1", "native_llm", "local-model")
    response = await app._assistant_complete_handler(request({**BODY, "model_binding":"auto", "qualification":expected}))
    assert response.status == 503
    app.pipeline_orchestrator._build_component.assert_not_called()


def test_recognition_can_offer_chat_action_and_diagnostic_with_conversation_context():
    from src.core.assistant_model import ASSISTANT_TOOLS, _validate

    def schema(name):
        return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}

    result = _validate({"tools": [schema(name) for name in sorted(ASSISTANT_TOOLS | {"request_action"})],
                        "messages": [{"role": "system", "content": "Read operations."},
                                     {"role": "user", "content": "Prior exchange."},
                                     {"role": "user", "content": "New question."}]})
    assert set(result.schemas) == ASSISTANT_TOOLS | {"request_action"}


def test_internal_rewrite_schema_and_no_tool_text_step_are_valid():
    from src.core.assistant_model import ASSISTANT_TOOLS, _validate
    name = "prepare_agent_text_update"
    assert name not in ASSISTANT_TOOLS  # not a general diagnostic or external proposal tool
    messages = [{"role":"system", "content":"Isolated rewrite."},
                {"role":"user", "content":"Operator request and exact untrusted field."}]
    result = _validate({"messages":messages,"tools":[{"type":"function", "function":{
        "name":name,"parameters":{"type":"object"}}}]})
    assert set(result.schemas) == {name}
    assert _validate({"messages":messages,"tools":[]}).schemas == {}


FROGMAN_PASSIVE_NAMES = frozenset({
    'fm_count_extensions', 'fm_count_trunks', 'fm_list_extensions',
    'fm_list_trunks', 'fm_list_ringgroups', 'fm_get_ringgroup',
    'fm_module_status', 'frogman_extension_context',
})


def test_pinned_frogman_passive_names_pass_the_closed_engine_request_boundary():
    from src.core.assistant_model import READ_TOOLS, _validate
    from pathlib import Path
    fixture = json.loads(Path(__file__).with_name('fixtures').joinpath('assistant_frogman_passive.json').read_text())
    tools = fixture['schemas']
    turn = _validate({'messages':[{'role':'user','content':'Read the configured inventory.'}], 'tools':tools})
    assert set(turn.schemas) == FROGMAN_PASSIVE_NAMES
    assert FROGMAN_PASSIVE_NAMES <= READ_TOOLS
    assert 'frogman_ringgroup_preview' not in READ_TOOLS


@pytest.mark.parametrize('name', [
    'fm_count_extensions_extra', 'fm_diagnose_extension', 'fm_diagnose_trunk',
    'fm_add_extension', 'fm_ringgroup_add_member', 'fm_ringgroup_remove_member',
    'frogman_execute', 'fm_*',
])
def test_frogman_passive_whitelist_does_not_admit_unreviewed_or_changing_tools(name):
    from src.core.assistant_model import InvalidRequest, _validate
    schema = {'type':'function','function':{'name':name,'parameters':{'type':'object'}}}
    with pytest.raises(InvalidRequest):
        _validate({'messages':[{'role':'user','content':'Read only.'}],'tools':[schema]})


@pytest.mark.asyncio
async def test_actual_admin_and_linked_chat_passive_schemas_cross_signed_engine_to_local_fake_provider():
    from pathlib import Path
    fixture_data = json.loads(Path(__file__).with_name('fixtures').joinpath('assistant_frogman_passive.json').read_text())
    schemas = {row['function']['name']: row for row in fixture_data['schemas']}
    payloads = []
    selected = None
    identifier = None

    async def models(_):
        return web.json_response({'data':[{'id':'local-model'}]})

    async def completion(req):
        assert req.headers['Authorization'] == 'Bearer fixture-secret-key'
        payload = await req.json()
        payloads.append(payload)
        assert selected in {row['function']['name'] for row in payload['tools']}
        assert len(payload['tools']) <= 3
        return web.json_response({'choices':[{'message':{'content':None,'tool_calls':[
            {'id':identifier,'type':'function','function':{
                'name':selected,'arguments':json.dumps(fixture_data['arguments'][selected])}}
        ]}}]})

    remote = web.Application()
    remote.router.add_get('/v1/models', models)
    remote.router.add_post('/v1/chat/completions', completion)
    runner = web.AppRunner(remote)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        url = 'http://127.0.0.1:%d/v1' % runner.addresses[0][1]
        raw = provider(url)
        app = engine({'native_llm':raw})
        defaults = OpenAIProviderConfig(**raw)
        app.pipeline_orchestrator._build_component.side_effect = lambda key, options: OpenAILLMAdapter(
            key, app.config, defaults, options)
        for audience, offers in fixture_data['offers'].items():
            assert audience in {'admin','linked_direct_admin'}
            assert set(offers) == FROGMAN_PASSIVE_NAMES
            for index, (selected, offer) in enumerate(offers.items()):
                identifier = audience+'-'+str(index)
                body = {'messages':[{'role':'user','content':offer['question']}],
                        'tools':[schemas[name] for name in offer['names']], 'max_tokens':42}
                response = await app._assistant_complete_handler(request(body))
                assert response.status == 200, response.text
                assert json.loads(response.text)['message']['tool_calls'] == [
                    {'id':identifier,'name':selected,'arguments':fixture_data['arguments'][selected]}]
                assert payloads[-1]['tools'] == body['tools']
        assert len(payloads) == 16
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize(("override", "status", "model"), [
    (None, 200, "local-model"), ("other-model", 200, "other-model"), ("unlisted-model", 503, None)])
async def test_operator_model_override_is_honoured_and_still_must_be_listed(override, status, model):
    from src.config import AppConfig
    sent = []
    async def models(_):
        return web.json_response({'data':[{'id':'local-model'}, {'id':'other-model'}]})
    async def completion(req):
        sent.append((await req.json())['model'])
        return web.json_response({'choices':[{'message':{'content':'ok'}}]})
    remote = web.Application()
    remote.router.add_get('/v1/models', models)
    remote.router.add_post('/v1/chat/completions', completion)
    fixture = web.AppRunner(remote)
    await fixture.setup()
    try:
        await web.TCPSite(fixture, '127.0.0.1', 0).start()
        raw = provider('http://127.0.0.1:%d/v1' % fixture.addresses[0][1])
        app = engine({'native_llm': raw})
        app.config.operator_assistant = AppConfig.model_fields['operator_assistant'].annotation(
            enabled=True, provider='native_llm', model=override)
        defaults = OpenAIProviderConfig(**raw)
        app.pipeline_orchestrator._build_component.side_effect = lambda key, options: OpenAILLMAdapter(
            key, app.config, defaults, options)
        response = await app._assistant_complete_handler(request())
        assert response.status == status
        if model:
            assert json.loads(response.body)['model'] == model and sent == [model]
        else:
            assert sent == []
    finally:
        await fixture.cleanup()


def test_operator_model_override_rejects_unsafe_ids():
    from pydantic import ValidationError
    from src.config import AppConfig
    with pytest.raises(ValidationError):
        AppConfig.model_fields['operator_assistant'].annotation(model='bad model')


def test_history_may_cite_a_known_tool_that_is_no_longer_offered():
    """A verification round offers reads only, but its history still holds the earlier request_action call."""
    from src.core.assistant_model import _validate, InvalidRequest
    read = {"type": "function", "function": {"name": "query_calls", "description": "", "parameters": {"type": "object"}}}
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "Restart the Admin service."},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "function": {"name": "request_action", "arguments": "{\"name\": \"service.restart\"}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "{\"card\": \"prepared\"}"},
        {"role": "system", "content": "Approval outcome from Core: executed"},
    ]
    turn = _validate({"messages": messages, "tools": [read], "max_tokens": 100})
    assert [m["role"] for m in turn["messages"]] == ["system", "user", "assistant", "tool", "system"]
    assert list(turn.schemas) == ["query_calls"]
    unknown = dict(messages[2], tool_calls=[{"id": "call_2", "function": {"name": "not_a_tool", "arguments": "{}"}}])
    with pytest.raises(InvalidRequest):
        _validate({"messages": [messages[0], messages[1], unknown], "tools": [read], "max_tokens": 100})

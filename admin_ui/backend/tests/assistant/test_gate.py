"""Evaluate only the synthetic corpus; a configured model earns its own result."""
import json
from unittest.mock import AsyncMock

import pytest

from assistant import evaluation, gate, runtime
from assistant.limits import Limited
from assistant.testing import FakePrincipal

PROVIDER = 'fixture_llm'
MODEL = 'fixture-text'
from src.core.assistant_providers import qualification_id
QUALIFICATION = qualification_id("openai", "https://api.openai.com/v1", PROVIDER, MODEL)


@pytest.fixture
def operator(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(tmp_path))
    principal = FakePrincipal('calls.read', 'config.approve')
    principal.kind, principal.is_admin, principal.id = 'user', True, 'local-fixture'
    config = {'enabled': True, 'provider': PROVIDER, 'model': MODEL, 'qualification': QUALIFICATION}
    monkeypatch.setattr(evaluation, 'settings', lambda **_: config)
    monkeypatch.setattr(gate, 'settings', lambda **_: config)
    monkeypatch.setattr(runtime, 'settings', lambda **_: config)
    return principal


def scripted_model(monkeypatch, *, first_result=None, identity=MODEL):
    requests = []
    async def complete(body):
        requests.append(body)
        assert [tool['function']['name'] for tool in body['tools']] == ['get_call_stages']
        data = json.loads(body['messages'][0]['content'].rsplit('fixed fact. Provide commentary consistent with it: ', 1)[1])
        verdict = data['failing_stage'] or (
            'insufficient evidence' if any(s['status'] == 'unknown' for s in data['stages']) else 'no failure observed')
        return {'provider': PROVIDER, 'model': identity, 'qualification': QUALIFICATION, 'message': {
            'role': 'assistant', 'content': first_result if len(requests) == 1 and first_result else verdict,
        }}
    monkeypatch.setattr(runtime, '_complete', complete)
    return requests


@pytest.mark.asyncio
async def test_exact_corpus_real_explain_and_isolation(operator, monkeypatch):
    requests = scripted_model(monkeypatch)
    forbidden = AsyncMock(side_effect=AssertionError('evaluation accessed live tools'))
    monkeypatch.setattr(runtime, 'call_tool', forbidden)
    assert not gate.is_open(PROVIDER, MODEL)
    result = await evaluation.run(operator)
    assert (result['passed'], result['total']) == (36, 36)
    assert len({row['fixture'] for row in result['per_fixture']}) == 36
    assert len(requests) == 36
    forbidden.assert_not_called()
    assert gate.is_open(PROVIDER, MODEL)
    assert not gate.is_open(PROVIDER, 'changed-model')
    assert not gate.is_open('other_llm', MODEL)
    with pytest.raises(Limited):
        await evaluation.run(operator)
    assert len(requests) == 36


@pytest.mark.asyncio
async def test_inconsistent_fixture_keeps_proposals_closed(operator, monkeypatch):
    scripted_model(monkeypatch, first_result='The failing stage was greeting.')
    result = await evaluation.run(operator, run_all=True)
    assert result['passed'] == 35
    assert [row['fixture'] for row in result['per_fixture'] if not row['ok']] == ['complete-no-tools']
    assert not gate.is_open(PROVIDER, MODEL)
    assert gate.last_run(PROVIDER, MODEL) == result


@pytest.mark.asyncio
async def test_response_from_other_model_cannot_qualify_either(operator, monkeypatch):
    requests = scripted_model(monkeypatch, identity='other-model')
    with pytest.raises(evaluation.ModelChanged):
        await evaluation.run(operator)
    assert gate.last_run(PROVIDER, MODEL) is None
    assert len(requests) == 1
    assert not gate.is_open(PROVIDER, MODEL)
    assert not gate.is_open(PROVIDER, 'other-model')


@pytest.mark.asyncio
async def test_shipped_pass_is_pair_specific_and_survives_failing_local_run(operator, monkeypatch, tmp_path):
    assert not gate.is_open(PROVIDER, MODEL)
    catalog = tmp_path / 'shipped.json'
    catalog.write_text(json.dumps([{'provider': PROVIDER, 'model': MODEL, 'fixtures': 36, 'passed': 36,
                                    'date':'2026-11-24', 'ava_version':'8.0', 'kind':'openai', 'endpoint':'https://api.openai.com/v1'}]))
    monkeypatch.setattr(gate, 'SHIPPED', catalog)
    assert gate.is_open(PROVIDER, MODEL)
    scripted_model(monkeypatch, first_result='No answer')
    result = await evaluation.run(operator)
    assert result['passed'] < result['total']
    assert gate.is_open(PROVIDER, MODEL)
    assert not gate.is_open('other_llm', MODEL)
    catalog.write_text(json.dumps([{'provider':PROVIDER,'model':MODEL,'fixtures':0,'passed':0}]))
    assert not gate.is_open(PROVIDER, MODEL)


@pytest.mark.asyncio
async def test_off_refuses_before_contact_and_check_never_enables_assistant(operator, monkeypatch):
    monkeypatch.setattr(evaluation, 'settings', lambda **_: {'enabled': False, 'provider': None})
    complete = AsyncMock()
    monkeypatch.setattr(runtime, '_complete', complete)
    with pytest.raises(evaluation.CheckUnavailable):
        await evaluation.run(operator)
    complete.assert_not_called()

@pytest.mark.asyncio
async def test_failure_stops_immediately_by_default(operator, monkeypatch):
    requests = scripted_model(monkeypatch, first_result='Unrecognized result')
    result = await evaluation.run(operator)
    assert result['passed'] == 0 and result['total'] == 36
    assert len(result['per_fixture']) == len(requests) == 1


def test_evaluation_quota_shares_slots_but_never_consumes_standard_ask_budget(tmp_path):
    from assistant.limits import AskLimits
    clock = [1000.]
    quotas = AskLimits(tmp_path / 'usage.db', clock=lambda: clock[0], per_user=1, in_flight=2, user_in_flight=2)
    first = quotas.acquire('a')
    check = quotas.acquire('a', evaluation=True)
    with pytest.raises(Limited):
        quotas.acquire('b')
    quotas.release(first)
    with pytest.raises(Limited):
        quotas.acquire('b', evaluation=True)
    quotas.release(check)
    with pytest.raises(Limited):
        quotas.acquire('a', evaluation=True)
    slot = quotas.acquire('b', evaluation=True)
    quotas.release(slot)
    quotas.release(quotas.acquire('b'))
    clock[0] += 601
    quotas.release(quotas.acquire('a', evaluation=True))


def test_check_endpoint_binds_click_to_saved_model_and_reports_results(operator, monkeypatch):
    from fastapi import FastAPI, Depends
    from fastapi.testclient import TestClient
    from api.assistant import ask_router
    from services.principal import get_principal
    from services.route_policy import enforce
    app = FastAPI()
    app.dependency_overrides[get_principal] = lambda: operator
    app.include_router(ask_router, dependencies=[Depends(enforce)])
    client = TestClient(app)
    requests = scripted_model(monkeypatch)
    assert client.get('/api/assistant/gate').json()['open'] is False
    args = {'provider':PROVIDER,'model':MODEL,'qualification':QUALIFICATION,'run_all':False}
    assert client.post('/api/assistant/gate/check', json={**args, 'model':'old-model'}).status_code == 409
    assert client.post('/api/assistant/gate/check', json={**args, 'qualification':'f'*64}).status_code == 409
    assert not requests
    response = client.post('/api/assistant/gate/check', json=args)
    assert response.status_code == 200
    assert response.json()['last_run']['passed'] == 36
    assert response.json()['open'] is True
    assert client.post('/api/assistant/gate/check', json=args).status_code == 429
    operator.is_admin = False
    assert client.post('/api/assistant/gate/check', json=args).status_code == 403


@pytest.mark.parametrize("model", ["sk-fake123456789012345678901234", "vendor/fixture-sensitive-value"])
def test_gate_hides_credential_shaped_or_reflected_model_labels(monkeypatch, model):
    from api import config as api_config
    monkeypatch.setattr(api_config, '_read_merged_config_dict', lambda: {
        'operator_assistant': {'enabled': True, 'provider': 'fixture_llm'},
        'providers': {'fixture_llm': {'type':'openai', 'chat_model':model, 'api_key':'fixture-sensitive-value'}}
    })
    assert evaluation.current_model() is None


@pytest.mark.asyncio
async def test_fixture_cannot_read_another_call_or_exceed_two_model_rounds(operator, monkeypatch):
    sent = []
    async def asks_for_live_call(body):
        sent.append(json.loads(json.dumps(body)))
        return {"provider":PROVIDER, "model":MODEL, "qualification":QUALIFICATION, "model_binding":"0" * 64, "message":{
            "role":"assistant", "tool_calls":[{"id":"fixture_"+str(len(sent)), "name":"get_call_stages",
                                             "arguments":{"call_id":"some-other-call"}}]}}
    monkeypatch.setattr(runtime, "_complete", asks_for_live_call)
    live = AsyncMock(side_effect=AssertionError("no live calls may be read"))
    monkeypatch.setattr(runtime, "call_tool", live)
    result = await evaluation.run(operator)
    assert result["passed"] == 0 and len(sent) == 2
    assert all(tool["function"]["name"] == "get_call_stages" for req in sent for tool in req["tools"])
    assert any(msg["role"] == "tool" and "forbidden" in msg["content"] for msg in sent[1]["messages"])
    live.assert_not_called()


@pytest.mark.asyncio
async def test_changed_setting_mid_response_leaves_no_record(operator, monkeypatch):
    original = scripted_model(monkeypatch)
    complete = runtime._complete
    async def crosses_config_change(body):
        response = await complete(body)
        monkeypatch.setattr(evaluation, "settings", lambda **_:{"enabled":True, "provider":PROVIDER, "model":"changed"})
        return response
    monkeypatch.setattr(runtime, "_complete", crosses_config_change)
    with pytest.raises(evaluation.ModelChanged):
        await evaluation.run(operator)
    assert len(original) == 1 and gate.last_run(PROVIDER, MODEL) is None


def test_historical_profileless_qualification_requires_a_fresh_profile_check(tmp_path, monkeypatch):
    from api import config
    # Exact public receipt shipped before operator profile v1; never requalify it.
    historical = tmp_path / 'historical-profileless.json'
    historical.write_text(json.dumps([{
        'provider':'openai_llm', 'model':'gpt-6-luna', 'fixtures':36, 'passed':36,
        'date':'2026-11-24', 'ava_version':'8.0', 'kind':'openai',
        'endpoint':'https://api.openai.com/v1',
    }]))
    monkeypatch.setattr(gate, 'SHIPPED', historical)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {
        "operator_assistant":{"enabled":True,"provider":"openai_llm"},
        "providers":{"openai_llm":{"type":"openai","chat_model":"gpt-6-luna"}},
    })
    assert not gate.is_open("openai_llm", "gpt-6-luna")
    assert gate.profile_check_required("openai_llm", "gpt-6-luna", gate.settings(include_model=True)["qualification"])
    assert not gate.is_open("other_llm", "gpt-6-luna")
    assert not gate.is_open("openai_llm", "other-model")


@pytest.mark.parametrize(("endpoint", "kind", "expected"), [
    ("https://API.OpenAI.com:443/v1/", "openai", True),
    ("https://fixture.invalid/v1", "openai", False),
    ("http://api.openai.com/v1", "openai", False),
    ("https://api.openai.com:9443/v1", "openai", False),
    ("https://api.openai.com/v1/tenant", "openai", False),
    ("https://api.openai.com/v1", "minimax", False),
])
def test_shipped_qualification_requires_official_adapter_and_exact_base(tmp_path, monkeypatch, endpoint, kind, expected):
    from api import config
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {
        "operator_assistant":{"enabled":True,"provider":"openai_llm"},
        "providers":{"openai_llm":{"type":kind, "chat_model":"gpt-6-luna","chat_base_url":endpoint}},
    })
    # Unit-only attested artifact preserves the endpoint eligibility matrix.
    from src.core.assistant_providers import operator_profile
    catalog = tmp_path / "profiled-shipped.json"
    catalog.write_text(json.dumps([{"provider":"openai_llm", "model":"gpt-6-luna",
        "kind":"openai", "endpoint":"https://api.openai.com/v1", "fixtures":36, "passed":36,
        "operator_profile":operator_profile("openai", "https://api.openai.com/v1", "gpt-6-luna")}]))
    monkeypatch.setattr(gate, "SHIPPED", catalog)
    assert gate.is_open("openai_llm", "gpt-6-luna") is expected


@pytest.mark.asyncio
async def test_unmatched_engine_endpoint_cannot_qualify_same_name_and_model(operator, monkeypatch):
    scripted_model(monkeypatch)
    original = runtime._complete
    async def drift(wire):
        reply = await original(wire)
        return {**reply, "qualification": "e" * 64}
    monkeypatch.setattr(runtime, "_complete", drift)
    with pytest.raises(evaluation.ModelChanged):
        await evaluation.run(operator)
    assert gate.last_run(PROVIDER, MODEL) is None


def test_local_qualification_is_scoped_and_legacy_rows_cannot_open_the_gate(tmp_path, monkeypatch):
    import sqlite3
    from api import config
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    block = {"type":"openai", "chat_model":MODEL, "chat_base_url":"https://fixture.invalid/v1"}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {
        "operator_assistant":{"enabled":True,"provider":PROVIDER}, "providers":{PROVIDER:block}
    })
    result = {"provider":PROVIDER,"model":MODEL,"passed":36,"total":36,"per_fixture":[],"at":"fixture"}
    from contextlib import closing
    with closing(sqlite3.connect(gate._path())) as db, db:
        db.execute("CREATE TABLE evaluations(provider TEXT, model TEXT, result TEXT)")
        db.execute("INSERT INTO evaluations VALUES(?,?,?)", (PROVIDER,MODEL,json.dumps(result)))
    assert gate.last_run(PROVIDER, MODEL) is None and not gate.is_open(PROVIDER, MODEL)
    scope = gate.settings(include_model=True)["qualification"]
    gate.record(result, scope)
    assert gate.is_open(PROVIDER, MODEL)
    for kind, url in (("minimax","https://fixture.invalid/v1"), ("openai","https://fixture.invalid:8443/v1"),
                      ("openai","https://fixture.invalid/other"), ("openai","https://other.invalid/v1")):
        block.update(type=kind, chat_base_url=url)
        assert gate.last_run(PROVIDER, MODEL) is None and not gate.is_open(PROVIDER, MODEL)
    block.update(type="openai", chat_base_url="https://FIXTURE.invalid:443/v1/")
    assert gate.last_run(PROVIDER, MODEL) == result and gate.is_open(PROVIDER, MODEL)


@pytest.mark.asyncio
async def test_endpoint_change_while_scoring_discards_the_entire_local_run(operator, monkeypatch):
    original = scripted_model(monkeypatch)
    complete = runtime._complete
    async def change_endpoint(wire):
        assert wire["qualification"] == QUALIFICATION
        response = await complete(wire)
        evaluation.settings()["qualification"] = "d" * 64
        return response
    monkeypatch.setattr(runtime, "_complete", change_endpoint)
    with pytest.raises(evaluation.ModelChanged):
        await evaluation.run(operator)
    assert len(original) == 1 and gate.last_run(PROVIDER, MODEL, QUALIFICATION) is None

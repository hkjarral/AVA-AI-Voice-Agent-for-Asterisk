"""Actual current consumer semantics for old/new-shaped engine receipts, no provider I/O."""
import pytest
from assistant import runtime
from assistant.testing import FakePrincipal
from assistant.limits import AskLimits


@pytest.fixture
def receipt_consumer(tmp_path,monkeypatch):
    monkeypatch.setattr(runtime,'settings',lambda **kwargs:{'enabled':True,'provider':'fixture_llm',
        'model':'fixture-model','qualification':'f'*64})
    monkeypatch.setattr(runtime,'AskLimits',lambda:AskLimits(tmp_path/'asks.db',per_user=100))
    principal=FakePrincipal('calls.read','config.read')
    async def complete(wire):
        return {'provider':'fixture_llm','model':'fixture-model','qualification':'e'*64,'model_binding':'1'*64,
            'operator_profile':{'version':1,'api':'chat_completions','reasoning_effort':'none'},
            'message':{'role':'assistant','content':'Synthetic read answer.','tool_calls':[]}}
    monkeypatch.setattr(runtime,'_complete',complete)
    return principal


async def test_unpinned_core_read_accepts_extra_profile_metadata_without_claiming_qualification(receipt_consumer):
    answer=await runtime.ask(receipt_consumer,'Read the synthetic status.')
    assert answer.text=='Synthetic read answer.'
    # The current/legacy Answer model has no profile or qualification attestation.
    assert 'operator_profile' not in answer.model_dump()


async def test_explicit_qualification_rejects_mismatched_engine_receipt(receipt_consumer):
    with pytest.raises(runtime.ModelChanged):
        await runtime._answer(receipt_consumer,'Read synthetic status.',None,{},[],'fixture_llm',
                              evaluation_model='fixture-model',evaluation_qualification='f'*64)


@pytest.fixture
def profiled_operator(tmp_path,monkeypatch):
    from api import config
    from assistant import evaluation,gate,settings
    from services.accounts import AccountStore
    tmp_path.chmod(0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(tmp_path))
    AccountStore()
    # These cases exercise local receipt qualification without an independent
    # bundled approval. The real packaged approval has its own control below.
    catalog=tmp_path/'no-bundled-approval.json'
    catalog.write_text('[]')
    monkeypatch.setattr(gate,'SHIPPED',catalog)
    block={'type':'openai','chat_model':'gpt-6-luna','reasoning_effort':'low'}
    monkeypatch.setattr(config,'_read_merged_config_dict',lambda:{'operator_assistant':{'enabled':True,'provider':'openai_llm'},
        'providers':{'openai_llm':block}})
    monkeypatch.setattr(runtime,'AskLimits',lambda:AskLimits(tmp_path/'asks.db',per_user=100))
    monkeypatch.setattr(evaluation,'AskLimits',lambda:AskLimits(tmp_path/'asks.db',per_user=100))
    principal=FakePrincipal('calls.read','config.approve');principal.kind='user';principal.is_admin=True;principal.id='synthetic-operator'
    return principal,settings.settings(include_model=True),block


def profile_completion(monkeypatch,saved,*,profile=True):
    import json
    async def complete(wire):
        assert wire['qualification']==saved['qualification']
        data=json.loads(wire['messages'][0]['content'].rsplit('fixed fact. Provide commentary consistent with it: ',1)[1])
        verdict=data['failing_stage'] or ('insufficient evidence' if any(s['status']=='unknown' for s in data['stages']) else 'no failure observed')
        return {'provider':'openai_llm','model':'gpt-6-luna','qualification':saved['qualification'],
            **({'operator_profile':saved['operator_profile']} if profile else {}),
            'message':{'role':'assistant','content':verdict}}
    monkeypatch.setattr(runtime,'_complete',complete)



def test_packaged_luna_receipt_opens_matching_profile_without_local_run(profiled_operator,monkeypatch):
    import json
    from pathlib import Path
    from assistant import gate
    _,saved,_=profiled_operator
    packaged=Path(gate.__file__).with_name('evaluated_models.json')
    monkeypatch.setattr(gate,'SHIPPED',packaged)
    row=next(row for row in json.loads(packaged.read_text())
             if (row['provider'],row['model'])==('openai_llm','gpt-6-luna'))
    assert row['passed']==row['fixtures']==36
    assert row['operator_profile']==saved['operator_profile']
    assert gate.last_run('openai_llm','gpt-6-luna') is None
    assert gate.is_open('openai_llm','gpt-6-luna')


def test_historical_profileless_luna_row_cannot_open_new_gate(profiled_operator,tmp_path,monkeypatch):
    import json
    from assistant import gate
    # Pin the exact historical public row independently of future paid artifacts.
    historical = tmp_path / 'historical-profileless.json'
    historical.write_text(json.dumps([{
        'provider':'openai_llm', 'model':'gpt-6-luna', 'fixtures':36, 'passed':36,
        'date':'2026-11-24', 'ava_version':'8.0', 'kind':'openai',
        'endpoint':'https://api.openai.com/v1',
    }]))
    monkeypatch.setattr(gate, 'SHIPPED', historical)
    _,saved,_=profiled_operator
    assert saved['operator_profile']['reasoning_effort']=='none'
    assert not gate.is_open('openai_llm','gpt-6-luna')
    assert gate.profile_check_required('openai_llm','gpt-6-luna',saved['qualification'])


async def test_attested_normal_36_fixture_run_opens_only_current_profile(profiled_operator,monkeypatch):
    from assistant import evaluation,gate
    from src.core import assistant_providers
    principal,saved,_=profiled_operator
    profile_completion(monkeypatch,saved)
    result=await evaluation.run(principal)
    assert result['passed']==result['total']==36
    assert result['operator_profile']==saved['operator_profile']
    assert gate.is_open('openai_llm','gpt-6-luna')
    monkeypatch.setattr(assistant_providers,'OPERATOR_PROFILE_VERSION',2)
    assert not gate.is_open('openai_llm','gpt-6-luna')


@pytest.mark.parametrize("engine_profile", ["missing", "different"])
async def test_missing_engine_profile_refuses_check_without_writing_receipt(profiled_operator,monkeypatch,engine_profile):
    from assistant import evaluation,gate
    principal,saved,_=profiled_operator
    profile_completion(monkeypatch,saved,profile=engine_profile=="different")
    if engine_profile=="different":
        original=runtime._complete
        async def mismatched(wire):
            result=await original(wire)
            result['operator_profile']={**result['operator_profile'],'version':0}
            return result
        monkeypatch.setattr(runtime,'_complete',mismatched)
    with pytest.raises(runtime.ModelProfileMismatch):await evaluation.run(principal)
    assert gate.last_run('openai_llm','gpt-6-luna') is None
    assert not gate.is_open('openai_llm','gpt-6-luna')


def test_profile_label_alone_cannot_record_passing_receipt(profiled_operator):
    from assistant import gate
    _,saved,_=profiled_operator
    with pytest.raises(ValueError,match='attested'):
        gate.record({'provider':'openai_llm','model':'gpt-6-luna','passed':36,'total':36},saved['qualification'])
    assert gate.last_run('openai_llm','gpt-6-luna') is None


def test_unrelated_provider_existing_receipt_and_identity_are_unchanged(profiled_operator):
    import hashlib,json
    from assistant import gate,settings
    _,_,block=profiled_operator
    block.update(chat_model='other-model',chat_base_url='https://compatible.invalid/v1')
    saved=settings.settings(include_model=True)
    legacy=hashlib.sha256(json.dumps(['openai_llm','other-model','openai','https','compatible.invalid',443,'/v1'],separators=(',',':')).encode()).hexdigest()
    assert saved['qualification']==legacy and 'operator_profile' not in saved
    result={'provider':'openai_llm','model':'other-model','passed':36,'total':36}
    gate.record(result,saved['qualification'])
    assert gate.is_open('openai_llm','other-model')


def test_legacy_local_luna_receipt_stays_closed_and_mock_profiled_row_is_scoped(profiled_operator,monkeypatch,tmp_path):
    import hashlib,json,sqlite3
    from assistant import gate
    from services.sqlite_files import ensure_private_database
    _,saved,_=profiled_operator
    legacy=hashlib.sha256(json.dumps(['openai_llm','gpt-6-luna','openai','https','api.openai.com',443,'/v1'],separators=(',',':')).encode()).hexdigest()
    path=gate._path();ensure_private_database(path,tighten_existing=False)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE qualified_evaluations(provider TEXT,model TEXT,qualification TEXT,result TEXT,PRIMARY KEY(provider,model,qualification))')
        db.execute('INSERT INTO qualified_evaluations VALUES(?,?,?,?)',('openai_llm','gpt-6-luna',legacy,json.dumps({'provider':'openai_llm','model':'gpt-6-luna','passed':36,'total':36})))
    assert not gate.is_open('openai_llm','gpt-6-luna',legacy)
    # Unit-only mocked artifact; the shipped file is never rewritten.
    shipped=tmp_path/'mock-evaluated-models.json'
    row={'provider':'openai_llm','model':'gpt-6-luna','kind':'openai','endpoint':'https://api.openai.com/v1',
         'fixtures':36,'passed':36,'operator_profile':saved['operator_profile']}
    shipped.write_text(json.dumps([row]));monkeypatch.setattr(gate,'SHIPPED',shipped)
    assert gate.is_open('openai_llm','gpt-6-luna')
    row['operator_profile']={**saved['operator_profile'],'version':0};shipped.write_text(json.dumps([row]))
    assert not gate.is_open('openai_llm','gpt-6-luna')


async def test_new_profile_admin_still_allows_read_with_old_engine_receipt(receipt_consumer,monkeypatch):
    saved={'enabled':True,'provider':'fixture_llm','model':'fixture-model','qualification':'f'*64,
           'operator_profile':{'version':1,'api':'chat_completions','reasoning_effort':'none','service_tier':'default'}}
    monkeypatch.setattr(runtime,'settings',lambda **kwargs:saved)
    async def old_engine(wire):
        return {'provider':'fixture_llm','model':'fixture-model','qualification':'e'*64,
                'message':{'role':'assistant','content':'Old engine read answer.'}}
    monkeypatch.setattr(runtime,'_complete',old_engine)
    assert (await runtime.ask(receipt_consumer,'Read synthetic status.')).text=='Old engine read answer.'
    with pytest.raises(runtime.ModelProfileMismatch):
        await runtime._answer(receipt_consumer,'Read synthetic status.',None,{},[],'fixture_llm',
                              evaluation_model='fixture-model',evaluation_qualification='f'*64)


async def test_unavailable_old_engine_check_writes_no_profile_receipt(profiled_operator,monkeypatch):
    from assistant import evaluation,gate
    principal,_,_=profiled_operator
    async def unavailable(wire):
        raise runtime.CompletionUnavailable('none')
    monkeypatch.setattr(runtime,'_complete',unavailable)
    with pytest.raises(runtime.ModelProfileMismatch):
        await evaluation.run(principal)
    assert gate.last_run('openai_llm','gpt-6-luna') is None


def test_profile_gate_and_recognized_api_error_give_actual_update_steps(profiled_operator,monkeypatch):
    from fastapi import FastAPI,Depends
    from fastapi.testclient import TestClient
    from api.assistant import ask_router
    from assistant import evaluation,gate
    from services.principal import get_principal
    from services.route_policy import enforce
    principal,saved,_=profiled_operator
    app=FastAPI();app.dependency_overrides[get_principal]=lambda:principal
    app.include_router(ask_router,dependencies=[Depends(enforce)])
    client=TestClient(app)
    status=client.get('/api/assistant/gate')
    assert status.status_code==200
    assert status.json()['reason']=='profile_check_required'
    assert status.json()['instructions']==gate.PROFILE_STEPS
    assert 'Configuration proposals stay off until it passes' in status.json()['instructions']
    profile_completion(monkeypatch,saved,profile=False)
    response=client.post('/api/assistant/gate/check',json={key:saved[key] for key in ('provider','model','qualification')})
    assert response.status_code==409
    assert response.json()['detail']=={'code':'operator_profile_mismatch','message':gate.PROFILE_STEPS}
    assert gate.last_run('openai_llm','gpt-6-luna') is None


def test_bot_profile_refusal_matches_numbered_admin_steps(profiled_operator):
    from assistant import gate
    from assistant.dispatcher import ToolError
    from assistant.tools.propose import require_qualified_model
    from services.agent_response_words import refusal_sentence
    with pytest.raises(ToolError) as refused:
        require_qualified_model()
    assert refused.value.code=='profile_check_required'
    wording=refusal_sentence(refused.value.code)
    assert wording==gate.PROFILE_STEPS
    assert 'Configuration proposals stay off until it passes' in wording
    assert 'Changes stay off' not in wording


@pytest.mark.parametrize('commentary',['', 'The failing stage was greeting.'])
async def test_attested_bad_answer_records_failed_fixture_without_model(profiled_operator,monkeypatch,commentary):
    from assistant import evaluation,gate
    principal,saved,_=profiled_operator
    profile_completion(monkeypatch,saved)
    original_complete=runtime._complete
    async def bad_answer(wire):
        result=await original_complete(wire)
        result['message']['content']=commentary
        return result
    monkeypatch.setattr(runtime,'_complete',bad_answer)
    answers=[]
    original_answer=runtime._answer
    async def observed(*args,**kwargs):
        answer=await original_answer(*args,**kwargs);answers.append(answer);return answer
    monkeypatch.setattr(runtime,'_answer',observed)
    result=await evaluation.run(principal)
    assert result['passed']==0 and result['total']==36
    assert len(result['per_fixture'])==1 and result['per_fixture'][0]['ok'] is False
    assert answers[0].model is None
    assert result['operator_profile']==saved['operator_profile']
    assert gate.last_run('openai_llm','gpt-6-luna')==result
    assert not gate.is_open('openai_llm','gpt-6-luna')
    assert '_operator_profile_attested' not in answers[0].model_dump()


def test_private_attestation_cannot_be_deserialized_or_published():
    answer=runtime.Answer.model_validate({'text':'Synthetic answer.','_operator_profile_attested':True})
    assert not answer._operator_profile_attested
    assert '_operator_profile_attested' not in answer.model_dump()
    assert '_operator_profile_attested' not in runtime.Answer.model_json_schema()['properties']

"""No-network operator-only inference profile regressions using real OpenAI payload projection."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from src.config import OpenAIProviderConfig
from src.core.assistant_model import AssistantModel,_validate
from src.pipelines.base import LLMResponse
from src.pipelines.openai import OpenAILLMAdapter


class Content:
    def __init__(self,body):self.body=body
    async def iter_chunked(self,_):yield self.body


class Models:
    status=200
    def __init__(self,model):self.content=Content(json.dumps({'data':[{'id':model}]}).encode())
    async def __aenter__(self):return self
    async def __aexit__(self,*_):return False


@pytest.mark.parametrize('model',['gpt-6-luna','gpt-6-sol'])
@pytest.mark.parametrize('configured',['low','high',None])
async def test_operator_classifier_and_tool_answer_use_same_explicit_none_profile(monkeypatch,model,configured):
    raw={'type':'openai','enabled':True,'api_key':'synthetic-not-a-credential','chat_model':model,
         'chat_base_url':'https://api.openai.com/v1','reasoning_effort':configured,'capabilities':['llm']}
    config=SimpleNamespace(providers={'openai_llm':raw},operator_assistant={'enabled':True,'provider':'openai_llm'},
                           llm=SimpleNamespace(prompt='Voice persona unchanged'))
    defaults=OpenAIProviderConfig(**raw)
    orchestrator=Mock()
    orchestrator._build_component.side_effect=lambda key,options:OpenAILLMAdapter(key,config,defaults,options)
    engine=SimpleNamespace(config=config,pipeline_orchestrator=orchestrator)
    payloads=[]
    async def ensure(component):component._session=SimpleNamespace(get=lambda *args,**kwargs:Models(model))
    async def stop(component):pass
    async def generate(component,call_id,transcript,context,options):
        merged=component._compose_options(options)
        payload=component._build_chat_payload(transcript,context,merged)
        class Response:
            status=200
            content=Content(json.dumps({'choices':[{'message':{'content':'synthetic','tool_calls':[]}}]}).encode())
            async def __aenter__(self):return self
            async def __aexit__(self,*_):return False
        def post(url,**kwargs):
            payloads.append(kwargs['json']);return Response()
        return await context.send(SimpleNamespace(post=post),'https://api.openai.com/v1/chat/completions',payload)
    monkeypatch.setattr(OpenAILLMAdapter,'_ensure_session',ensure)
    monkeypatch.setattr(OpenAILLMAdapter,'stop',stop)
    monkeypatch.setattr(OpenAILLMAdapter,'generate',generate)
    assistant=AssistantModel()
    schema={'type':'function','function':{'name':'call_stats','parameters':{'type':'object','properties':{}}}}
    for tools,limit in [([],128),([schema],1200)]:
        turn=_validate({'messages':[{'role':'user','content':'Synthetic operator request.'}], 'tools':tools,'max_tokens':limit})
        assert await assistant.complete(engine,turn) is not None
    assert [p.get('reasoning_effort') for p in payloads]==['none','none']
    assert [p['max_completion_tokens'] for p in payloads]==[128,1200]
    assert all(p['service_tier']=='default' for p in payloads)
    assert raw['reasoning_effort']==configured and defaults.reasoning_effort==configured


@pytest.mark.parametrize('effort',['low','high',None])
def test_generic_voice_projection_keeps_its_configured_effort(effort):
    cfg=OpenAIProviderConfig(api_key='synthetic-not-a-credential',chat_model='gpt-6-sol',reasoning_effort=effort)
    adapter=OpenAILLMAdapter('openai_llm',None,cfg)
    options=adapter._compose_options({'tools':[],'max_tokens':128})
    payload=adapter._build_chat_payload('synthetic',{},options)
    assert payload.get('reasoning_effort')==effort
    assert cfg.reasoning_effort==effort


def test_other_official_model_keeps_supported_profile_in_generic_adapter():
    cfg=OpenAIProviderConfig(api_key='synthetic-not-a-credential',chat_model='gpt-6.2-sol',reasoning_effort='high')
    adapter=OpenAILLMAdapter('openai_llm',None,cfg)
    options=adapter._compose_options({'tools':[],'max_tokens':128})
    assert adapter._build_chat_payload('synthetic',{},options)['reasoning_effort']=='high'


def test_operator_binding_distinguishes_effective_profile_changes():
    assistant=AssistantModel()
    identity={'provider':'openai_llm','model':'gpt-6-sol','kind':'openai','endpoint':'https://api.openai.com/v1'}
    none=SimpleNamespace(**identity,operator_profile={'version':1,'api':'chat_completions','reasoning_effort':'none'})
    changed=SimpleNamespace(**identity,operator_profile={'version':2,'api':'chat_completions','reasoning_effort':'low'})
    assert assistant._binding(none)!=assistant._binding(changed)


@pytest.mark.parametrize('model',['gpt-6-luna','gpt-6-sol'])
def test_profiled_qualification_identity_does_not_reuse_legacy_tuple_hash(model):
    import hashlib
    from src.core.assistant_providers import qualification_id
    legacy=hashlib.sha256(json.dumps(['openai_llm',model,'openai','https','api.openai.com',443,'/v1'],
                                    separators=(',',':')).encode()).hexdigest()
    assert qualification_id('openai','https://api.openai.com/v1','openai_llm',model)!=legacy


@pytest.mark.parametrize('model,endpoint',[
    ('gpt-6-luna-unverified','https://api.openai.com/v1'),
    ('gpt-6.1-sol','https://api.openai.com/v1'),
    ('gpt-6-luna','https://compatible.invalid/v1'),
    ('gpt-6-sol','http://api.openai.com/v1'),
])
def test_unrelated_model_or_endpoint_keeps_legacy_identity_and_no_override(model,endpoint):
    import hashlib
    from urllib.parse import urlsplit
    from src.core.assistant_providers import _choices,qualification_id
    raw={'type':'openai','chat_model':model,'chat_base_url':endpoint,'reasoning_effort':'high'}
    choice=_choices(SimpleNamespace(providers={'openai_llm':raw}))[0]
    assert choice.operator_profile is None
    url=urlsplit(endpoint);port=url.port or (443 if url.scheme=='https' else 80)
    old=hashlib.sha256(json.dumps(['openai_llm',model,'openai',url.scheme,url.hostname,port,url.path.rstrip('/')],separators=(',',':')).encode()).hexdigest()
    assert qualification_id('openai',endpoint,'openai_llm',model)==old

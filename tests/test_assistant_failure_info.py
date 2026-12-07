"""Operator-only model failures remain diagnosable at INFO without request data."""
import asyncio,json,logging,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import aiohttp
import pytest
from src.config import OpenAIProviderConfig
from src.core.assistant_model import AssistantModel,ProviderError
from src.pipelines.openai import OpenAILLMAdapter

SECRET='invented-sensitive-api-key-and-request'
BODY={'messages':[{'role':'user','content':SECRET}],'tools':[],'max_tokens':128,
      'provider':'openai_llm','model_binding':'auto'}


class Response:
    def __init__(self,status,doc):self.status=status;self.raw=json.dumps(doc).encode();self.content=self
    async def __aenter__(self):return self
    async def __aexit__(self,*args):return False
    async def iter_chunked(self,_):yield self.raw


@pytest.mark.parametrize('failure,code',[('timeout','discovery_timeout'),('connection','discovery_connection'),
    ('http','discovery_http'),('missing','discovery_not_listed'),('invalid','discovery_invalid_catalog')])
async def test_discovery_failure_logs_only_closed_class_at_info(monkeypatch,caplog,failure,code):
    raw={'type':'openai','chat_model':'gpt-6-luna','api_key':SECRET,'chat_base_url':'https://api.openai.com/v1'}
    cfg=SimpleNamespace(providers={'openai_llm':raw},operator_assistant={'enabled':True,'provider':'openai_llm'},llm=SimpleNamespace(prompt=SECRET))
    defaults=OpenAIProviderConfig(**raw)
    class Session:
        def get(self,*args,**kwargs):
            if failure=='timeout':raise TimeoutError(SECRET)
            if failure=='connection':raise aiohttp.ClientConnectionError(SECRET)
            if failure=='invalid':raise ProviderError(SECRET)
            return Response(503 if failure=='http' else 200,{'data':[],'untrusted':SECRET})
    async def ensure(component):component._session=Session()
    monkeypatch.setattr(OpenAILLMAdapter,'_ensure_session',ensure)
    monkeypatch.setattr(OpenAILLMAdapter,'stop',AsyncMock())
    engine=SimpleNamespace(config=cfg,pipeline_orchestrator=SimpleNamespace(_build_component=lambda name,options:OpenAILLMAdapter(name,cfg,defaults,options)))
    request=SimpleNamespace(content_type='application/json',transport=SimpleNamespace(is_closing=lambda:False))
    with caplog.at_level(logging.INFO,logger='src.core.assistant_model'):
        response=await AssistantModel().handle(engine,request,json.dumps(BODY).encode())
    assert response.status==503
    records=[r for r in caplog.records if r.name=='src.core.assistant_model' and 'operator_model_failure' in r.getMessage()]
    assert any('code='+code in r.getMessage() and r.levelno==logging.INFO for r in records)
    assert any('code=no_capable_provider' in r.getMessage() for r in records)
    assert SECRET not in caplog.text and 'https://' not in caplog.text


async def test_actual_default_info_console_reports_failure_without_debug(tmp_path):
    script='''import asyncio,json
from types import SimpleNamespace
from src.logging_config import configure_logging
from src.core.assistant_model import AssistantModel
configure_logging()
async def main():
 model=AssistantModel()
 async def unavailable(*args):return None
 model.complete=unavailable
 request=SimpleNamespace(content_type='application/json',transport=SimpleNamespace(is_closing=lambda:False))
 response=await model.handle(None,request,json.dumps({'messages':[{'role':'user','content':'invented-sensitive-api-key-and-request'}],'tools':[]}).encode())
 assert response.status==503
asyncio.run(main())
'''
    result=subprocess.run([sys.executable,'-B','-c',script],cwd=Path(__file__).resolve().parents[1],
        env={'PYTHONPATH':str(Path(__file__).resolve().parents[1]),'LOG_LEVEL':'INFO','LOG_TO_FILE':'0'},capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert 'operator_model_failure' in result.stdout and 'no_capable_provider' in result.stdout
    assert SECRET not in result.stdout+result.stderr


@pytest.mark.parametrize('failure,status,code',[('busy',429,'busy'),('timeout',504,'timeout'),
    ('invalid',400,'invalid_request'),('disconnect',499,'client_disconnected'),('provider',502,'provider_error')])
async def test_handler_failure_preserves_status_and_safe_info(monkeypatch,caplog,failure,status,code):
    from src.core.assistant_model import PeerDisconnected
    model=AssistantModel()
    if failure=='busy':model.in_flight=2
    async def failed(*args):
        if failure=='timeout':raise TimeoutError(SECRET)
        if failure=='disconnect':raise PeerDisconnected(SECRET)
        raise RuntimeError(SECRET)
    monkeypatch.setattr(model,'complete',failed)
    request=SimpleNamespace(content_type='application/json',transport=SimpleNamespace(is_closing=lambda:False))
    with caplog.at_level(logging.INFO,logger='src.core.assistant_model'):
        response=await model.handle(None,request,b'not JSON' if failure=='invalid' else json.dumps(BODY).encode())
    assert response.status==status and json.loads(response.body)['error']==code
    records=[r for r in caplog.records if r.name=='src.core.assistant_model' and 'operator_model_failure' in r.getMessage()]
    assert len(records)==1 and records[0].levelno==logging.INFO
    assert 'code='+code in records[0].getMessage()
    assert SECRET not in caplog.text


async def test_successful_handler_emits_no_failure_info(monkeypatch,caplog):
    from src.pipelines.base import LLMResponse
    model=AssistantModel()
    choice=SimpleNamespace(provider='fixture',model='synthetic',kind='openai',endpoint='https://api.openai.com/v1',operator_profile=None)
    monkeypatch.setattr(model,'complete',AsyncMock(return_value=(choice,LLMResponse(text='Synthetic answer.',tool_calls=[]))))
    request=SimpleNamespace(content_type='application/json',transport=SimpleNamespace(is_closing=lambda:False))
    with caplog.at_level(logging.INFO,logger='src.core.assistant_model'):
        response=await model.handle(None,request,json.dumps(BODY).encode())
    assert response.status==200
    assert 'operator_model_failure' not in caplog.text

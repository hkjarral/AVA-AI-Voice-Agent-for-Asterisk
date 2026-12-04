"""Core connection and rejected completions expose only safe failure classifications."""
import logging
import httpx
import pytest
from assistant import runtime

SECRET='invented-sensitive-url-key-input'


@pytest.mark.parametrize('failure,code',[('unconfigured','unconfigured'),('connection','connection'),
    ('timeout','connect_timeout'),('http','http_error'),('read_timeout','timeout'),('invalid','invalid_response'),('pairing','pairing_unavailable')])
async def test_core_model_failure_is_classified_at_info(monkeypatch,caplog,failure,code):
    from services import pairing_checks,engine_pairing
    monkeypatch.setattr(pairing_checks,'model_loopback_targets',lambda path:[] if failure=='unconfigured' else ['https://'+SECRET+'.invalid'])
    def signed(*args):
        if failure=='pairing':raise engine_pairing.PairingUnavailable()
        return b'{}',{'Authorization':SECRET}
    monkeypatch.setattr(engine_pairing,'signed_json_request',signed)
    class Response:
        status_code=200 if failure in {'read_timeout','invalid'} else 503
        headers={'X-AVA-Delivery':SECRET}
        async def __aenter__(self):return self
        async def __aexit__(self,*args):return False
        async def aiter_bytes(self):
            if failure=='read_timeout':raise httpx.ReadTimeout(SECRET)
            yield SECRET.encode()
    class Client:
        def __init__(self,*args,**kwargs):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*args):return False
        def stream(self,*args,**kwargs):
            if failure=='connection':raise httpx.ConnectError(SECRET)
            if failure=='timeout':raise httpx.ConnectTimeout(SECRET)
            return Response()
    monkeypatch.setattr(runtime.httpx,'AsyncClient',Client)
    with caplog.at_level(logging.INFO,logger='assistant.runtime'):
        with pytest.raises((runtime.CompletionUnavailable,httpx.ReadTimeout,ValueError)):await runtime._complete({'messages':[{'role':'user','content':SECRET}]})
    records=[r for r in caplog.records if r.name=='assistant.runtime' and 'operator_model_failure' in r.getMessage()]
    assert any('code='+code in r.getMessage() and r.levelno==logging.INFO for r in records)
    assert SECRET not in caplog.text and 'https://' not in caplog.text

import json
from unittest.mock import Mock

import httpx
import pytest

from services.google_live_validation import refresh_vertex_credentials


def test_vertex_validation_refuses_foreign_token_uri_before_transport(tmp_path,monkeypatch):
    path=tmp_path/'credentials.json'
    path.write_text(json.dumps({'token_uri':'https://outside.invalid/token'}))
    transport=Mock(side_effect=AssertionError('no transport permitted'))
    monkeypatch.setattr(httpx,'AsyncClient',transport)
    with pytest.raises(ValueError,match='Google'):
        refresh_vertex_credentials(str(path))
    transport.assert_not_called()


@pytest.mark.parametrize('response',['ok','redirect','oversized','second_request'])
def test_vertex_exchange_is_bounded_official_only_and_never_follows_redirects(tmp_path,monkeypatch,response):
    from google.oauth2 import service_account
    path=tmp_path/'credentials.json'
    path.write_text(json.dumps({'token_uri':'https://oauth2.googleapis.com/token'}))
    captured=[]
    def handler(request):
        captured.append(request)
        return httpx.Response(302,headers={'Location':'https://outside.invalid/token'}) if response=='redirect' else httpx.Response(200,content=b'x'*(70000 if response=='oversized' else 2))
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:real(transport=httpx.MockTransport(handler),**kwargs))
    class Credentials:
        def refresh(self,request):
            reply=request('https://oauth2.googleapis.com/token',method='POST',body=b'synthetic',headers={})
            assert reply.status==200
            if response=='second_request': request('https://oauth2.googleapis.com/token',method='POST')
    monkeypatch.setattr(service_account.Credentials,'from_service_account_info',lambda *args,**kwargs:Credentials())
    if response=='ok': assert isinstance(refresh_vertex_credentials(str(path)),Credentials)
    else:
        with pytest.raises(ValueError): refresh_vertex_credentials(str(path))
    assert len(captured)==1 and str(captured[0].url)=='https://oauth2.googleapis.com/token'


@pytest.mark.asyncio
@pytest.mark.parametrize('status',[200,302])
async def test_google_vertex_backup_uses_the_bounded_normal_validation_path(tmp_path,monkeypatch,status):
    from google.oauth2 import service_account
    from services.chat_engine_health import _probe
    import settings
    monkeypatch.setattr(settings,'ENV_PATH',str(tmp_path/'.env'))
    path=tmp_path/'credentials.json';path.write_text(json.dumps({'token_uri':'https://oauth2.googleapis.com/token'}))
    class Credentials:
        expiry=None
        def refresh(self,request): request('https://oauth2.googleapis.com/token',method='POST',body=b'synthetic')
    monkeypatch.setattr(service_account.Credentials,'from_service_account_info',lambda *args,**kwargs:Credentials())
    requests=[]
    def handler(request):
        requests.append(request)
        return httpx.Response(status,headers={'Location':'https://outside.invalid/token'},content=b'{}')
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    result=await _probe('backup',{'providers':{'backup':{'type':'google_live','use_vertex_ai':True,
        'credentials_path':str(path),'api_key_file':'/unused-developer-key'}}})
    assert result is (status==200)
    assert len(requests)==1 and requests[0].url.host=='oauth2.googleapis.com'

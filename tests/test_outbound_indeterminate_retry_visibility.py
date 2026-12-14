"""Lost retry responses retain the same bounded consent visibility window."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from src.ari_client import ARIClient, ARICommandResponse
from src.engine import Engine
from tests.test_outbound_readback_receipts import Response

def client_for(first, *, retry_status=503, repeat=False, requests=None):
    calls = []; reads = 0; posts = 0
    client = ARIClient.__new__(ARIClient); client.http_url = "http://fixture.invalid/ari"
    @asynccontextmanager
    async def request(method, url, **kwargs):
        nonlocal reads, posts
        calls.append(method)
        if requests is not None:
            requests.append((method, url, kwargs))
        if method == "POST":
            posts += 1
            yield Response(503 if posts == 1 else retry_status, {})
        else:
            reads += 1
            if reads == 1:
                yield Response(404, {"message":"Provided variable was not found"})
            elif repeat or reads == 2:
                yield first
            else:
                yield Response(200, {"value":"1"})
    client.http_session = SimpleNamespace(request=request)
    return client, calls

@pytest.mark.asyncio
@pytest.mark.parametrize("retry_status", [500,503])
@pytest.mark.parametrize("first", [Response(404,{"message":"Provided variable was not found"}),Response(200,{"value":"0"})],ids=["missing","stale"])
async def test_lost_retry_response_polls_without_a_third_post(retry_status, first):
    requests = []
    engine = Engine.__new__(Engine); engine.ari_client, calls = client_for(first,retry_status=retry_status,requests=requests)
    assert await engine._apply_outbound_safety_net_var("channel-1","AAVA_CONSENT_ENABLED","1",required=True,verify_readback=True) == "confirmed"
    assert calls == ["POST","GET","POST","GET","GET"]
    url = "http://fixture.invalid/ari/channels/channel-1/variable"
    post = {"json":{"variable":"AAVA_CONSENT_ENABLED","value":"1"},"params":None,"allow_redirects":False}
    get = {"json":None,"params":{"variable":"AAVA_CONSENT_ENABLED"},"allow_redirects":False}
    # Assert outside the fake transport so client exception handling cannot
    # hide an incorrect target, submitted value, variable or redirect option.
    assert requests == [("POST",url,post),("GET",url,get),("POST",url,post),("GET",url,get),("GET",url,get)]

@pytest.mark.asyncio
async def test_lost_retry_visibility_keeps_original_remaining_deadline(monkeypatch):
    import src.engine as em
    monkeypatch.setattr(em,"OUTBOUND_SAFETY_NET_RECONCILIATION_TIMEOUT_SECONDS",0.08)
    posts, reads = [], []
    async def write(*_): posts.append(1); return None,503
    async def read(*_):
        reads.append(1)
        if len(reads)==1: await asyncio.sleep(0.05)
        return ARICommandResponse(404,reason="Provided variable was not found")
    engine = Engine.__new__(Engine);engine.ari_client=SimpleNamespace(set_channel_var_result=write,get_channel_var_response=read)
    started=asyncio.get_running_loop().time()
    assert await engine._apply_outbound_safety_net_var("channel-1","AAVA_CONSENT_ENABLED","1",required=True,verify_readback=True)=="unconfirmed"
    assert 0.07 <= asyncio.get_running_loop().time()-started <0.5
    assert len(posts)==2 and len(reads)==2

@pytest.mark.asyncio
@pytest.mark.parametrize("status",[400,404,409])
async def test_explicit_retry_rejection_never_polls_into_success(status):
    engine=Engine.__new__(Engine);engine.ari_client,calls=client_for(Response(200,{"value":"1"}),retry_status=status)
    assert await engine._apply_outbound_safety_net_var("channel-1","AAVA_CONSENT_ENABLED","1",required=True,verify_readback=True)=="rejected"
    assert calls==["POST","GET","POST"]+(["GET"] if status==404 else [])

@pytest.mark.asyncio
@pytest.mark.parametrize("reason,expected",[("Provided channel was not found","channel_missing"),("unknown proxy404","unconfirmed")])
async def test_lost_retry_does_not_poll_channel_loss_or_unknown_read(reason,expected):
    engine=Engine.__new__(Engine);engine.ari_client,calls=client_for(Response(404,{"message":reason}))
    assert await engine._apply_outbound_safety_net_var("channel-1","AAVA_CONSENT_ENABLED","1",required=True,verify_readback=True)==expected
    assert calls==["POST","GET","POST","GET"]

@pytest.mark.asyncio
async def test_nonverification_retry_retains_single_read_behavior():
    engine=Engine.__new__(Engine);engine.ari_client,calls=client_for(Response(404,{"message":"Provided variable was not found"}))
    assert await engine._apply_outbound_safety_net_var("channel-1","AAVA_LEAD_NAME","1",required=False)=="unconfirmed"
    assert calls==["POST","GET","POST","GET"]

@pytest.mark.asyncio
async def test_lost_retry_poll_preserves_cancellation(monkeypatch):
    import src.engine as em
    entered=asyncio.Event()
    async def sleep(_): entered.set(); await asyncio.Future()
    monkeypatch.setattr(em.asyncio,"sleep",sleep)
    engine=Engine.__new__(Engine);engine.ari_client,calls=client_for(Response(404,{"message":"Provided variable was not found"}))
    task=asyncio.create_task(engine._apply_outbound_safety_net_var("channel-1","AAVA_CONSENT_ENABLED","1",required=True,verify_readback=True))
    try:
        await asyncio.wait_for(entered.wait(),timeout=3);task.cancel()
        with pytest.raises(asyncio.CancelledError): await asyncio.wait_for(asyncio.shield(task),timeout=3)
        assert calls==["POST","GET","POST","GET"]
    finally:
        if not task.done(): task.cancel()
        await asyncio.wait_for(asyncio.gather(task,return_exceptions=True),timeout=5)

@pytest.mark.asyncio
async def test_lost_retry_poll_stops_on_owner_retirement():
    retired=False;reads=0
    async def read(*_):
        nonlocal retired,reads
        reads+=1
        if reads==2: retired=True
        return ARICommandResponse(404,reason="Provided variable was not found")
    async def owner_retired(): return retired
    engine=Engine.__new__(Engine);engine.ari_client=SimpleNamespace(set_channel_var_result=AsyncMock(return_value=(None,503)),get_channel_var_response=read)
    assert await engine._apply_outbound_safety_net_var("channel-1","AAVA_CONSENT_ENABLED","1",required=True,verify_readback=True,owner_retired=owner_retired)=="retired"
    assert reads==2 and engine.ari_client.set_channel_var_result.await_count==2

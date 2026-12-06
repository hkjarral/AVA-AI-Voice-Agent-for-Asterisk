# SPDX-License-Identifier: Elastic-2.0
"""The reconnect diagnostic never outlives its verified Slack admission scope."""

import asyncio
from dataclasses import FrozenInstanceError, replace
from contextlib import asynccontextmanager
import logging
import re
from types import SimpleNamespace

import pytest

from ava_bot import core_client
from ava_bot.channels.base import Card, SentRef
from ava_bot.runtime import MESSAGE
from ava_bot.tests.test_ingress_recovery import native, until, UNREACHABLE
from ava_bot.tests.test_slack import Harness, envelope


PRIVATE_TEXT = "private fixture message never permitted in diagnostic logs"
PRIVATE_FAILURE = "private fixture SDK failure never permitted in diagnostic logs"
PRIVATE_TOKEN = "private-fixture-token-never-permitted-in-diagnostic-logs"


async def reconnect(h, *, succeeds=False):
    """Wait for a complete native reconnect attempt, including its close on failure."""
    api, channel = h['slack'].api, h['runtime'].sessions['slack'].channel
    previous = api.auth_calls
    api.frames.put_nowait({'type': 'disconnect'})
    await until(lambda: api.closed and not channel._peer.bound)
    h['slack'].retries.put_nowait(None)
    await until(lambda: api.auth_calls > previous and
                (channel._peer.bound if succeeds else api.closed))


@asynccontextmanager
async def pending_notice(h, *, queued=1, thread=None):
    """Hold proven-unsent input while a reconnect retires ordinary authority."""
    runtime = h['runtime']
    session = runtime.sessions['slack']
    retrying, release = asyncio.Event(), asyncio.Event()
    baseline, original_sleep = h['core'].post, runtime.ingress_sleep
    state = SimpleNamespace(session=session, channel=session.channel,
                            release=release, rejection=None,
                            registration_available=False, handshake_install=None)

    async def post(path, payload):
        if (payload.get('op') in {'connected', 'health'}
                and not state.registration_available):
            error = (state.rejection or core_client.CoreUnavailable)()
            error.args = (PRIVATE_FAILURE,)
            raise error
        if path == MESSAGE and 'want_receipt' in payload:
            h['attempts'].append(payload.copy())
            raise core_client.CoreNotSent()
        response = await baseline(path, payload)
        if payload.get('op') == 'handshake' and state.handshake_install is not None:
            response['install_id'] = state.handshake_install
        return response

    async def sleep(delay):
        h['tick'][0] += delay
        retrying.set()
        await release.wait()
        await asyncio.sleep(0)

    h['core'].post, runtime.ingress_sleep = post, sleep
    try:
        for number in range(1, queued + 1):
            if thread is None:
                h['offer'](PRIVATE_TEXT, number)
            else:
                frame = envelope('dm')
                frame['envelope_id'] = str(number)
                frame['payload']['event_id'] = 'Ev' + str(number)
                frame['payload']['event'].update(text=PRIVATE_TEXT, thread_ts=thread)
                h['slack'].api.frames.put_nowait(frame)
        await asyncio.wait_for(retrying.wait(), 1)
        await until(lambda: len(h['slack'].api.acks) == queued)
        yield state
    finally:
        release.set()
        h['core'].post, runtime.ingress_sleep = baseline, original_sleep


def assert_opaque_disposition(caplog, *, minimum=1):
    records = [record for record in caplog.records
               if record.name in {'ava_bot.runtime', 'ava_bot.channels.managed'}
               and record.getMessage().startswith('Ingress abandoned:')]
    assert len(records) >= minimum
    assert all(record.levelno == logging.INFO for record in records)
    assert all(re.fullmatch(r'Ingress abandoned: [A-Za-z][A-Za-z0-9_]*\.',
                            record.getMessage()) for record in records)
    for private in (PRIVATE_TEXT, PRIVATE_FAILURE, PRIVATE_TOKEN,
                    'D00000001', 'U00000001', 'T00000001', 'A00000001'):
        assert private not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('identity_field,changed', [
    ('team', 'T00000009'), ('user', 'U00000009'), ('app', 'A00000009'),
])
async def test_changed_slack_identity_suppresses_both_admitted_notices(
        identity_field, changed, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        channel = h['runtime'].sessions['slack'].channel
        contexts = capture_admissions(channel, h['slack'].api, monkeypatch)
        async with pending_notice(h, queued=2) as pending:
            original = getattr(h['slack'].api, identity_field)
            setattr(h['slack'].api, identity_field, changed)
            await reconnect(h)
            assert all(not channel.ingress_notice_valid(context) for context in contexts)
            # Returning to the original native identity without Core acceptance
            # cannot reauthorize capabilities invalidated by a known change.
            setattr(h['slack'].api, identity_field, original)
            previous = h['slack'].api.auth_calls
            h['slack'].retries.put_nowait(None)
            await until(lambda: h['slack'].api.auth_calls > previous and h['slack'].api.closed)
            assert all(not channel.ingress_notice_valid(context) for context in contexts)
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: pending.channel._work.size == 0)
            assert h['replies']() == []
            assert h['slack'].api.opened == []
            assert len(h['attempts']) == 1  # The queued input is never reposted.
            assert h['admitted'] == []
            assert_opaque_disposition(caplog, minimum=2)


@pytest.mark.asyncio
@pytest.mark.parametrize('token_field', ['token', 'app_token'])
async def test_changed_actual_client_token_suppresses_retained_notice(token_field, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        # These are the actual production SDK attributes read by the adapter.
        # Reverify successfully before capturing input, so the baseline is known.
        h['slack'].api.token = 'fixture-original-bot-token'
        h['slack'].api.app_token = 'fixture-original-app-token'
        await reconnect(h, succeeds=True)
        channel = h['runtime'].sessions['slack'].channel
        contexts = capture_admissions(channel, h['slack'].api, monkeypatch)
        async with pending_notice(h) as pending:
            original = getattr(h['slack'].api, token_field)
            setattr(h['slack'].api, token_field, PRIVATE_TOKEN)
            await reconnect(h)
            context, = contexts
            assert not channel.ingress_notice_valid(context)
            setattr(h['slack'].api, token_field, original)
            previous = h['slack'].api.auth_calls
            h['slack'].retries.put_nowait(None)
            await until(lambda: h['slack'].api.auth_calls > previous and h['slack'].api.closed)
            assert not channel.ingress_notice_valid(context)
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: pending.channel._work.size == 0)
            assert h['replies']() == []
            assert h['slack'].api.opened == []
            assert len(h['attempts']) == 1
            assert h['admitted'] == []
            assert_opaque_disposition(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize('rejection', [core_client.CoreRejected, core_client.StaleConfiguration])
async def test_definitive_registration_refusal_latches_without_notice_or_business_replay(
        rejection, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        async with pending_notice(h, queued=2) as pending:
            pending.rejection = rejection
            await reconnect(h)
            assert pending.session.registration_rejected
            # A later transport-only failure must not clear a definitive refusal.
            pending.rejection = None
            previous = h['slack'].api.auth_calls
            h['slack'].retries.put_nowait(None)
            await until(lambda: h['slack'].api.auth_calls > previous and h['slack'].api.closed)
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: pending.channel._work.size == 0)
            assert h['replies']() == []
            assert len(h['attempts']) == 1
            assert_opaque_disposition(caplog, minimum=2)


def capture_admissions(channel, api, monkeypatch):
    """Observe the real immutable admission hook; never substitute its result."""
    contexts = []
    baseline = channel.capture_ingress

    def capture(event):
        context = baseline(event)
        # The first event's scope exists before its native acknowledgement.
        assert len(api.acks) == len(contexts)
        contexts.append(context)
        return context

    monkeypatch.setattr(channel, 'capture_ingress', capture)
    return contexts


@pytest.mark.asyncio
async def test_fallback_capability_cannot_change_text_payload_or_original_thread(monkeypatch):
    async with native('slack', 'healthy') as h:
        channel = h['runtime'].sessions['slack'].channel
        contexts = capture_admissions(channel, h['slack'].api, monkeypatch)
        thread = '2000.123456'
        async with pending_notice(h, thread=thread) as pending:
            context, = contexts
            assert context is not None
            with pytest.raises(FrozenInstanceError):
                context.room = 'D00000009'
            await reconnect(h)
            for value in ('arbitrary private model text', Card('private', ())):
                with pytest.raises(TypeError):
                    await channel.send_ingress_failure(context, value)
            # A copy, including a changed destination, is not the admitted capability.
            for changed in (replace(context), replace(context, room='D00000009'),
                            replace(context, thread='2000.654321')):
                with pytest.raises(ConnectionError):
                    await channel.send_ingress_failure(changed)
            with pytest.raises(ConnectionError):
                await channel.send_text('D00000009', 'arbitrary private model text')
            with pytest.raises(ConnectionError):
                await channel.send_card('D00000009', Card('private', ()))
            with pytest.raises(ConnectionError):
                await channel.edit(SentRef('D00000001', '2000.123456'), 'arbitrary edit')
            with pytest.raises(ConnectionError):
                await channel.open_direct('U00000009')
            assert h['replies']() == []
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: channel._work.size == 0)
            assert h['replies']() == [UNREACHABLE]
            write, = h['slack'].api.writes
            assert write['channel'] == 'D00000001'
            assert write['thread_ts'] == thread
            assert 'blocks' not in write and 'attachments' not in write
            assert h['slack'].api.opened == []


@pytest.mark.asyncio
async def test_new_adapter_and_new_package_cannot_reuse_admitted_capability(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as old:
        channel = old['runtime'].sessions['slack'].channel
        contexts = capture_admissions(channel, old['slack'].api, monkeypatch)
        async with pending_notice(old) as pending:
            context, = contexts
            fresh = Harness()
            with pytest.raises(ConnectionError):
                await fresh.channel.send_ingress_failure(context)
            assert fresh.api.writes == []
            await old['runtime'].close()
            with pytest.raises(ConnectionError):
                await channel.send_ingress_failure(context)
            pending.release.set()
            assert old['replies']() == []
        # Same verified fixture identity and Core binding, fresh runtime/adapter.
        async with native('slack', 'healthy') as restarted:
            current = restarted['runtime'].sessions['slack'].channel
            with pytest.raises(ConnectionError):
                await current.send_ingress_failure(context)
            assert restarted['replies']() == []
            assert restarted['slack'].api.opened == []
        assert_opaque_disposition(caplog)


@pytest.mark.asyncio
async def test_quiesce_invalidates_admitted_notice_before_native_stop(caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        async with pending_notice(h, queued=2) as pending:
            await reconnect(h)
            await pending.channel.quiesce()
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: pending.channel._work.size == 0)
            assert h['replies']() == []
            assert len(h['attempts']) == 1
            assert_opaque_disposition(caplog, minimum=2)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', ['same_generation_token', 'generation', 'installation'])
async def test_authoritative_configuration_change_retires_original_notice_scope(
        changed, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        async with pending_notice(h, queued=2) as pending:
            if changed == 'same_generation_token':
                h['core'].channels['slack'] = {
                    **h['core'].channels['slack'], 'bot_token': PRIVATE_TOKEN,
                }
            elif changed == 'generation':
                h['core'].channels['slack'] = {
                    **h['core'].channels['slack'], 'generation': 8,
                }
            else:
                pending.handshake_install = '8' * 32
            await h['runtime'].refresh()  # Authenticated settings are actually consumed.
            assert h['runtime'].sessions.get('slack') is not pending.session
            assert pending.session.channel is None
            assert pending.session.authority is None
            assert h['replies']() == []
            assert h['slack'].api.writes == []
            assert len(h['attempts']) == 1
            assert h['admitted'] == []
            assert_opaque_disposition(caplog, minimum=2)


@pytest.mark.asyncio
async def test_successful_new_core_binding_cannot_restore_old_admission_scope(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        channel = h['runtime'].sessions['slack'].channel
        contexts = capture_admissions(channel, h['slack'].api, monkeypatch)
        async with pending_notice(h) as pending:
            context, = contexts
            h['core'].scope['slack'] = 'd' * 32
            pending.registration_available = True
            await reconnect(h, succeeds=True)
            assert pending.session.authority['installation_binding'] == 'd' * 32
            assert not channel.ingress_notice_valid(context)
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: channel._work.size == 0)
            assert h['replies']() == []
            assert len(h['attempts']) == 1 and h['admitted'] == []
            assert_opaque_disposition(caplog)


@pytest.mark.asyncio
async def test_native_notice_failure_is_bounded_and_logs_only_opaque_reason(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='ava_bot')
    async with native('slack', 'healthy') as h:
        attempted = []

        async def failed_write(**params):
            attempted.append(params.copy())
            raise ConnectionError(PRIVATE_FAILURE)

        monkeypatch.setattr(h['slack'].api, 'chat_postMessage', failed_write)
        async with pending_notice(h) as pending:
            await reconnect(h)
            h['tick'][0] = 43
            pending.release.set()
            await until(lambda: pending.channel._work.size == 0)
            assert 1 <= len(attempted) <= 3
            assert h['tick'][0] <= 53
            assert all(params['text'] == UNREACHABLE
                       and params['channel'] == 'D00000001'
                       and 'blocks' not in params and 'attachments' not in params
                       for params in attempted)
            assert h['replies']() == [] and h['slack'].api.opened == []
            assert len(h['attempts']) == 1 and h['admitted'] == []
            assert_opaque_disposition(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',[TimeoutError,ConnectionError])
async def test_temporary_auth_test_failure_keeps_two_acked_dms_eligible_after_same_scope_recovery(failure,monkeypatch):
    async with native('slack','healthy') as h:
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        baseline,offer=h['core'].post,h['offer']
        h['offer']=lambda text,key=1:offer(text+str(key),key)
        async with pending_notice(h,queued=2) as pending:
            auth=h['slack'].api.auth_test
            async def temporary():
                h['slack'].api.auth_calls+=1
                raise failure(PRIVATE_FAILURE)
            h['slack'].api.auth_test=temporary
            await reconnect(h)
            assert all(channel.ingress_notice_valid(context) for context in contexts)
            h['slack'].api.auth_test=auth
            h['core'].post=baseline
            h['slack'].retries.put_nowait(None)
            await until(lambda:channel._peer.bound and pending.session.authority is not None)
            pending.release.set()
            await until(lambda:channel._work.size==0)
            assert h['replies']()==[UNREACHABLE,'scoped reply']
            assert len(h['attempts'])==2 and h['attempts'][1]['text']==PRIVATE_TEXT+'2'
            assert len(h['admitted'])==1  # First old unsent request is noticed, not replayed.


@pytest.mark.asyncio
async def test_temporary_auth_failure_keeps_retained_fixed_notice_when_core_stays_down(monkeypatch):
    async with native('slack','healthy') as h:
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        async with pending_notice(h) as pending:
            async def temporary():
                h['slack'].api.auth_calls+=1
                raise TimeoutError(PRIVATE_FAILURE)
            h['slack'].api.auth_test=temporary
            await reconnect(h)
            assert channel.ingress_notice_valid(contexts[0])
            h['tick'][0]=43;pending.release.set()
            await until(lambda:channel._work.size==0)
            assert h['replies']()==[UNREACHABLE] and h['admitted']==[]
            assert len(h['attempts'])==1


@pytest.mark.asyncio
@pytest.mark.parametrize('token_field',['token','app_token'])
async def test_known_token_change_is_fenced_even_if_auth_test_times_out(token_field,monkeypatch,caplog):
    caplog.set_level(logging.INFO,logger='ava_bot')
    async with native('slack','healthy') as h:
        h['slack'].api.token='fixture-before-bot'
        h['slack'].api.app_token='fixture-before-app'
        await reconnect(h,succeeds=True)
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        async with pending_notice(h) as pending:
            setattr(h['slack'].api,token_field,PRIVATE_TOKEN)
            async def temporary():
                h['slack'].api.auth_calls+=1
                raise TimeoutError(PRIVATE_FAILURE)
            h['slack'].api.auth_test=temporary
            await reconnect(h)
            assert not channel.ingress_notice_valid(contexts[0])
            h['tick'][0]=43;pending.release.set()
            await until(lambda:channel._work.size==0)
            assert h['replies']()==[] and len(h['attempts'])==1
            assert_opaque_disposition(caplog)


def identity_failure(case):
    import aiohttp
    import ssl
    from slack_sdk.errors import SlackApiError
    if case=='connect_timeout':return aiohttp.ConnectionTimeoutError(PRIVATE_FAILURE)
    if case=='read_timeout':return aiohttp.SocketTimeoutError(PRIVATE_FAILURE)
    if case=='disconnect':return aiohttp.ServerDisconnectedError(PRIVATE_FAILURE)
    if case=='connector':return aiohttp.ClientConnectorError(None,OSError(111,PRIVATE_FAILURE))
    if case=='wrapped_tls':return aiohttp.ClientConnectorError(None,ssl.SSLError(PRIVATE_FAILURE))
    if case.startswith('http_'):return aiohttp.ClientResponseError(None,(),status=int(case[5:]),message=PRIVATE_FAILURE)
    if case=='ws_503':return aiohttp.WSServerHandshakeError(None,(),status=503,message=PRIVATE_FAILURE)
    if case=='invalid_url':return aiohttp.InvalidURL(PRIVATE_FAILURE)
    if case=='certificate':return aiohttp.ClientConnectorCertificateError(None,ssl.CertificateError(PRIVATE_FAILURE))
    if case=='tls':return aiohttp.ClientConnectorSSLError(None,ssl.SSLError(PRIVATE_FAILURE))
    if case=='fingerprint':return aiohttp.ServerFingerprintMismatch(b'a',b'b','fixture.invalid',443)
    if case=='payload':return aiohttp.ClientPayloadError(PRIVATE_FAILURE)
    if case=='content_type':return aiohttp.ContentTypeError(None,(),status=500,message=PRIVATE_FAILURE)
    if case=='unknown':return RuntimeError(PRIVATE_FAILURE)
    status,code={'sdk_503':(503,'internal_error'),'sdk_429':(429,'ratelimited'),
                 'sdk_auth':(401,'invalid_auth'),'sdk_scope':(200,'missing_scope'),
                 'sdk_revoked_503':(503,'token_revoked'),'sdk_unknown':(200,'unknown_failure'),
                 'sdk_malformed_503':(503,['malformed'])}[case]
    class Response(dict):pass
    response=Response(ok=False,error=code);response.status_code=status
    return SlackApiError(PRIVATE_FAILURE,response)


@pytest.mark.asyncio
@pytest.mark.parametrize('case,retained',[
    ('connect_timeout',True),('read_timeout',True),('disconnect',True),('connector',True),
    ('http_429',True),('http_503',True),('ws_503',True),('sdk_503',True),('sdk_429',True),
    ('http_401',False),('http_403',False),('invalid_url',False),('certificate',False),('tls',False),
    ('fingerprint',False),('wrapped_tls',False),('payload',False),('content_type',False),('unknown',False),
    ('sdk_auth',False),('sdk_scope',False),('sdk_revoked_503',False),('sdk_unknown',False),('sdk_malformed_503',False),
])
async def test_actual_preidentity_failure_classification_preserves_only_temporary_scope(case,retained,monkeypatch):
    async with native('slack','healthy') as h:
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        async with pending_notice(h):
            async def fail():
                h['slack'].api.auth_calls+=1
                raise identity_failure(case)
            h['slack'].api.auth_test=fail
            await reconnect(h)
            assert channel.ingress_notice_valid(contexts[0]) is retained


@pytest.mark.asyncio
async def test_cancelled_identity_probe_propagates_without_creating_authority(monkeypatch):
    async with native('slack','healthy') as h:
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        async with pending_notice(h):
            before=len([body for _,body in h['core'].posts if body.get('op')=='connected'])
            async def cancelled():raise asyncio.CancelledError
            h['slack'].api.auth_test=cancelled
            with pytest.raises(asyncio.CancelledError):await channel._peer.connect()
            assert channel.ingress_notice_valid(contexts[0])
            assert len([body for _,body in h['core'].posts if body.get('op')=='connected'])==before


@pytest.mark.asyncio
@pytest.mark.parametrize('changed',['team','user','bot_id','app'])
async def test_unpinned_known_identity_change_fences_before_later_socket_timeout(changed,monkeypatch,caplog):
    from ava_bot.tests import test_ingress_recovery as fixture_module
    caplog.set_level(logging.INFO,logger='ava_bot')
    monkeypatch.setattr(fixture_module,'Harness',lambda **kwargs:Harness(installation=None,**kwargs))
    async with native('slack','healthy') as h:
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        async with pending_notice(h) as pending:
            if changed=='team':h['slack'].api.team='T00000009'
            elif changed=='user':h['slack'].api.user='U00000009'
            elif changed=='app':h['slack'].api.bots_app='A00000009'
            else:
                auth=h['slack'].api.auth_test
                async def changed_bot():
                    result=await auth();result['bot_id']='B00000009';return result
                h['slack'].api.auth_test=changed_bot
            entered,release=asyncio.Event(),asyncio.Event()
            async def socket_timeout():
                entered.set();await release.wait();raise TimeoutError(PRIVATE_FAILURE)
            h['slack'].api.connect=socket_timeout
            h['slack'].api.frames.put_nowait({'type':'disconnect'})
            await until(lambda:h['slack'].api.closed)
            h['slack'].retries.put_nowait(None)
            try:
                await asyncio.wait_for(entered.wait(),1)
                assert not channel.ingress_notice_valid(contexts[0])  # Known fact precedes timeout.
                release.set()
                await until(lambda:h['slack'].api.closed)
                h['tick'][0]=43;pending.release.set()
                await until(lambda:channel._work.size==0)
                assert h['replies']()==[] and h['admitted']==[] and len(h['attempts'])==1
                assert_opaque_disposition(caplog)
            finally:release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize('body',[b'non-json binary failure','non-json text failure'])
async def test_real_sdk_malformed_failure_body_is_fenced_and_original_error_preserved(body,monkeypatch,caplog):
    from slack_sdk.web.async_slack_response import AsyncSlackResponse
    caplog.set_level(logging.INFO,logger='ava_bot')
    response=AsyncSlackResponse(client=None,http_verb='POST',api_url='https://fixture.invalid/auth.test',
                                req_args={},data=body,headers={},status_code=500)
    try:
        response.validate()
    except Exception as error:
        failure=error  # Binary SDK error construction itself raises ValueError.
    else:raise AssertionError('the actual SDK must reject this response')
    async with native('slack','healthy') as h:
        channel=h['runtime'].sessions['slack'].channel
        contexts=capture_admissions(channel,h['slack'].api,monkeypatch)
        async with pending_notice(h) as pending:
            async def fail():raise failure
            h['slack'].api.auth_test=fail
            with pytest.raises(type(failure)) as raised:
                await channel._peer.connect()
            assert raised.value is failure
            assert not channel.ingress_notice_valid(contexts[0])
            h['tick'][0]=43;pending.release.set()
            await until(lambda:channel._work.size==0)
            assert h['replies']()==[] and h['admitted']==[] and len(h['attempts'])==1
            assert_opaque_disposition(caplog)

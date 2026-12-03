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

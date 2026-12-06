# SPDX-License-Identifier: Elastic-2.0
"""Native ingress retries only proven-unsent work; ambiguous admission is never replayed."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from ava_bot import core_client
from ava_bot.channels.base import Message
from ava_bot.channels.telegram import TelegramChannel
from ava_bot.runtime import MESSAGE, Runtime
from ava_bot.tests.test_multi_runtime import Core
from ava_bot.tests.test_telegram import Api, message, until
from ava_bot.tests.test_slack import Harness, envelope
from ava_bot.tests.evolution_contract import evolution_harness

UNREACHABLE = "I couldn't reach AVA just now. Please send that again."
UNCERTAIN = "I'm not sure your last message reached AVA. If you don't get an answer shortly, please send it again."


@asynccontextmanager
async def native(name, mode):
    tick, attempts, admitted = [0.0], [], []
    core = Core()
    if name == 'slack':
        core.channels = {'slack': {'generation': 7, 'app_token': 'fixture', 'bot_token': 'fixture'}}
    else:
        core.channels = {name: core.channels[name]}
    baseline = core.post
    entered, release = asyncio.Event(), asyncio.Event()
    async def post(path, payload):
        if path == MESSAGE and 'want_receipt' in payload:
            attempts.append(payload.copy())
            entered.set()
            if mode in {'blocked', 'blocked_exhausted', 'blocked_ambiguous'}:
                await release.wait()
            if mode in {'exhausted', 'blocked_exhausted'} or (mode == 'outage' and tick[0] < 10):
                raise getattr(core_client, 'CoreNotSent', core_client.CoreUnavailable)()
            admitted.append(payload.copy())
            if mode in {'ambiguous', 'blocked_ambiguous'}:
                raise core_client.CoreUnavailable()
            if mode == 'slow':
                tick[0] += 50  # Preserve existing successful-request allowance beyond30s.
        return await baseline(path, payload)
    core.post = post
    api, slack, evo, driver = Api(), None, None, None
    def telegram(token, callback):
        return TelegramChannel(api=api, clock=lambda: 100, on_connected=callback, sleep=lambda _: asyncio.sleep(0))
    def make_slack(**kwargs):
        nonlocal slack
        slack = Harness(on_verified=kwargs['on_verified'])
        return slack.channel
    def make_evolution(**kwargs):
        nonlocal evo, driver
        evo, driver = evolution_harness([3000])
        evo._peer._on_verified = kwargs['on_verified']
        return evo
    runtime = Runtime(core, make_channel=telegram, make_slack=make_slack, make_evolution=make_evolution,
                      clock=lambda: 100, monotonic=lambda: tick[0])
    async def sleep(delay):
        tick[0] += delay
        await asyncio.sleep(0)
    runtime.ingress_sleep = sleep
    try:
        await runtime.refresh()
        await until(lambda: runtime.sessions[name].authority is not None)
        def offer(text='one', key=1):
            if name == 'telegram':
                api.incoming.put_nowait(message(key, 100, text=text))
            elif name == 'slack':
                frame = envelope('dm')
                frame['envelope_id'] = str(key)
                frame['payload']['event_id'] = 'Ev' + str(key)
                frame['payload']['event']['text'] = text
                slack.api.frames.put_nowait(frame)
            else:
                driver.offer(str(key), 3000, False, Message('15550002001@s.whatsapp.net', '15550002001@s.whatsapp.net', None, text))
        def replies():
            if name == 'telegram':
                return [value['text'] for value in api.replies]
            if name == 'slack':
                return [value['text'] for value in slack.api.writes]
            return [value for _, value in driver.sent]
        yield dict(runtime=runtime, offer=offer, replies=replies, tick=tick, attempts=attempts,
                   admitted=admitted, api=api, slack=slack, core=core, entered=entered, release=release)
    finally:
        release.set()
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['telegram', 'slack', 'whatsapp'])
@pytest.mark.parametrize('mode,expected', [('outage', 'scoped reply'), ('exhausted', UNREACHABLE), ('ambiguous', UNCERTAIN), ('slow', 'scoped reply')])
async def test_native_ingress_has_bounded_unsent_recovery_and_no_ambiguous_repost(name, mode, expected):
    async with native(name, mode) as h:
        h['offer']()
        await until(lambda: expected in h['replies']())
        assert h['replies']() == [expected]
        if mode == 'outage':
            assert len(h['attempts']) > 1 and len(h['admitted']) == 1
            assert 10 <= h['tick'][0] <= 30
        elif mode == 'exhausted':
            assert not h['admitted'] and 30 <= h['tick'][0] <= 31
        else:
            assert len(h['attempts']) == 1 and len(h['admitted']) == 1


@pytest.mark.asyncio
async def test_telegram_offset_waits_for_acceptance_and_kill_before_acceptance_leaves_redelivery():
    async with native('telegram', 'blocked') as h:
        h['offer']()
        await h['entered'].wait()
        assert not any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates')
        await h['runtime'].close()  # Package stops strictly before the fake Core accepts.
        assert not h['admitted']
        assert not any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates')
    async with native('telegram', 'healthy') as recovered:
        recovered['offer']()  # Provider's unacknowledged update is redelivered.
        await until(lambda: recovered['replies']() == ['scoped reply'])
        assert len(recovered['admitted']) == 1


@pytest.mark.asyncio
async def test_slack_retry_keeps_conversation_order_across_senders_without_blocking_other_rooms():
    async with native('slack', 'outage') as h:
        sleeping, resume = asyncio.Event(), asyncio.Event()
        original_sleep = h['runtime'].ingress_sleep
        first = True
        async def sleep(delay):
            nonlocal first
            await original_sleep(delay)
            if first:
                first = False
                sleeping.set()
                await resume.wait()
        h['runtime'].ingress_sleep = sleep
        try:
            h['offer']('one')
            await asyncio.wait_for(sleeping.wait(), 1)
            def add(text, user, room, key):
                frame = envelope('dm')
                frame['envelope_id'] = key
                frame['payload']['event_id'] = 'Ev' + key
                frame['payload']['event'].update(user=user, channel=room, text=text)
                h['slack'].api.frames.put_nowait(frame)
            add('two', 'U00000003', 'D00000001', 'second')
            add('queued-three', 'U00000005', 'D00000001', 'fourth')
            add('queued-four', 'U00000006', 'D00000001', 'fifth')
            add('other', 'U00000004', 'D00000002', 'third')
            await until(lambda: any(payload['text'] == 'other' for payload in h['admitted']))
            assert not any(payload['text'] == 'two' for payload in h['attempts'])
            resume.set()
            await until(lambda: any(payload['text'] == 'two' for payload in h['admitted']))
            assert [payload['text'] for payload in h['admitted'] if payload['text'] in {'one', 'two'}] == ['one', 'two']
        finally:
            resume.set()


@pytest.mark.asyncio
async def test_telegram_failed_ack_redelivery_does_not_repeat_accepted_core_work():
    async with native('telegram', 'healthy') as h:
        failed = asyncio.Event()
        original = h['api'].call
        async def call(method, **params):
            if method == 'getUpdates' and params.get('offset') == 2 and not failed.is_set():
                assert len(h['admitted']) == 1
                failed.set()
                raise ConnectionError('synthetic failed native acknowledgement')
            return await original(method, **params)
        h['api'].call = call
        h['offer']()
        await asyncio.wait_for(failed.wait(), 1)
        h['offer']()  # Same update, still retained by the provider.
        await until(lambda: any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates'))
        assert len(h['attempts']) == 1 and len(h['admitted']) == 1
        assert h['replies']() == ['scoped reply']


@pytest.mark.asyncio
@pytest.mark.parametrize('path,text', [('/internal/chat/proposal-decision', 'confirm'), ('/internal/chat/redeem', '/start avl_'+'f'*22)])
@pytest.mark.parametrize('failure', ['ambiguous', 'unsent'])
async def test_native_control_posts_retry_only_proven_unsent_and_never_replay_ambiguity(path, text, failure):
    async with native('telegram', 'healthy') as h:
        baseline, attempted, accepted = h['core'].post, [], []
        async def post(target, payload):
            if target == path:
                attempted.append(payload.copy())
                if failure == 'unsent' and len(attempted) < 3:
                    raise core_client.CoreNotSent()
                accepted.append(payload.copy())
                if failure == 'ambiguous':
                    raise core_client.CoreUnavailable()
                if target.endswith('/redeem'):
                    return {'linked': True}
            return await baseline(target, payload)
        h['core'].post = post
        update = message(1, 100, text=text)
        if text == 'confirm':
            update['message']['reply_to_message'] = {'message_id': 444}
        h['api'].incoming.put_nowait(update)
        expected = UNCERTAIN if failure == 'ambiguous' else ('Your AVA account is linked.' if path.endswith('/redeem') else 'scoped reply')
        await until(lambda: h['replies']() == [expected])
        assert len(attempted) == (1 if failure == 'ambiguous' else 3)
        assert len(accepted) == 1
        assert all(payload == attempted[0] for payload in attempted)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['ambiguous', 'unsent'])
async def test_native_callback_keeps_immutable_approval_proof_across_unsent_retry(failure):
    from ava_bot.channels.base import Button, Card
    async with native('telegram', 'healthy') as h:
        channel = h['runtime'].sessions['telegram'].channel
        await channel.send_card('77', Card('action_review', (('Status', 'pending'),),
                                           (Button('Confirm', 'confirm', 'b'*32, 1, 'a'*64),)))
        token = h['api'].replies[-1]['reply_markup']['inline_keyboard'][0][0]['callback_data']
        h['api'].replies.clear()
        baseline, attempted = h['core'].post, []
        async def post(path, payload):
            if path == '/internal/chat/proposal-decision':
                attempted.append(payload.copy())
                if failure == 'unsent' and len(attempted) < 3:
                    raise core_client.CoreNotSent()
                if failure == 'ambiguous':
                    raise core_client.CoreUnavailable()
            return await baseline(path, payload)
        h['core'].post = post
        h['api'].incoming.put_nowait({'update_id': 1, 'callback_query': {'id': 'fixture-click',
            'from': {'id': 77, 'is_bot': False}, 'message': {'message_id': 92, 'date': 100, 'chat': {'id': 77, 'type': 'private'}}, 'data': token}})
        await until(lambda: h['replies']() == [UNCERTAIN if failure == 'ambiguous' else 'scoped reply'])
        assert len(attempted) == (1 if failure == 'ambiguous' else 3)
        assert attempted[0]['proof']['id'] == 'b'*32
        assert all(payload == attempted[0] for payload in attempted)


@pytest.mark.asyncio
async def test_telegram_session_retirement_cannot_turn_unsent_retry_into_terminal_ack(monkeypatch):
    async with native('telegram', 'outage') as h:
        sleeping, retry, closing_entered, finish_close = (asyncio.Event() for _ in range(4))
        original_sleep = h['runtime'].ingress_sleep
        async def sleep(delay):
            await original_sleep(delay)
            sleeping.set()
            await retry.wait()
        h['runtime'].ingress_sleep = sleep
        current = h['runtime'].sessions['telegram']
        original_stop = current.stop_worker
        async def stop_worker():
            closing_entered.set()
            await finish_close.wait()
            await original_stop()
        monkeypatch.setattr(current, 'stop_worker', stop_worker)
        closing = None
        try:
            h['offer']()
            await asyncio.wait_for(sleeping.wait(), 1)
            closing = asyncio.create_task(h['runtime'].close())
            await asyncio.wait_for(closing_entered.wait(), 1)
            retry.set()  # Handler wakes after authority retired, before native stop.
            for _ in range(10):
                await asyncio.sleep(0)
            assert len(h['attempts']) == 1 and not h['admitted']
            assert not any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates')
            finish_close.set()
            await closing
            h['runtime'].ingress_sleep = original_sleep
            await h['runtime'].refresh()
            h['offer']()  # Still-unacknowledged provider update returns to the new adapter.
            await until(lambda: h['replies']() == ['scoped reply'])
            assert len(h['admitted']) == 1
        finally:
            retry.set()
            finish_close.set()
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)


@pytest.mark.asyncio
async def test_failed_native_ambiguity_notice_never_replays_business_post():
    async with native('telegram', 'ambiguous') as h:
        attempted_notice = asyncio.Event()
        original = h['api'].call
        async def call(method, **params):
            if method == 'sendMessage':
                attempted_notice.set()
                raise ConnectionError('synthetic native notice unavailable')
            return await original(method, **params)
        h['api'].call = call
        h['offer']()
        await asyncio.wait_for(attempted_notice.wait(), 1)
        h['offer']()  # Duplicate native delivery must not turn ambiguity into a second Core admission.
        for _ in range(10):
            await asyncio.sleep(0)
        assert len(h['attempts']) == 1 and len(h['admitted']) == 1
        assert not h['replies']()  # Delivery is not claimed when the native notice call failed.


@pytest.mark.asyncio
@pytest.mark.parametrize('native_cost,expected_attempts', [(0, 3), (4, 2)])
async def test_native_failure_notice_is_bounded_and_never_reposts_business(native_cost, expected_attempts, caplog):
    async with native('telegram', 'ambiguous') as h:
        original, attempts = h['api'].call, []
        async def call(method, **params):
            if method == 'sendMessage':
                attempts.append(params.copy())
                h['tick'][0] += native_cost
                raise ConnectionError('synthetic unavailable native messaging')
            return await original(method, **params)
        h['api'].call = call
        h['offer']()
        await until(lambda: any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates'))
        assert len(attempts) == expected_attempts
        assert h['tick'][0] <= 10
        assert all(payload['text'] == UNCERTAIN for payload in attempts)
        assert len(h['attempts']) == 1 and len(h['admitted']) == 1
        warnings = [record.message for record in caplog.records if 'notice could not be delivered' in record.message]
        assert len(warnings) == 1 and 'conversation ' in warnings[0]
        assert 'one' not in warnings[0]


@pytest.mark.asyncio
async def test_real_slack_sdk_notice_failure_obeys_native_retry_budget(caplog):
    from slack_sdk.errors import SlackApiError
    async with native('slack', 'ambiguous') as h:
        calls = []
        async def fail(**params):
            calls.append(params.copy())
            raise SlackApiError('synthetic SDK failure', {'ok': False, 'error': 'synthetic_error'})
        h['slack'].api.chat_postMessage = fail
        h['offer']()
        await until(lambda: any('notice could not be delivered' in record.message for record in caplog.records))
        assert len(calls) == 3 and h['tick'][0] <= 10
        assert len(h['attempts']) == 1 and len(h['admitted']) == 1
        warnings = [record.message for record in caplog.records if 'notice could not be delivered' in record.message]
        assert len(warnings) == 1
        assert 'synthetic SDK failure' not in warnings[0] and 'synthetic_error' not in warnings[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('changed_scope', [False, True])
async def test_peer_reverification_preserves_quoted_control_payload_only_for_exact_scope(changed_scope):
    async with native('telegram', 'healthy') as h:
        current = h['runtime'].sessions['telegram']
        baseline, attempts = h['core'].post, []
        retrying, release = asyncio.Event(), asyncio.Event()
        original_sleep = h['runtime'].ingress_sleep
        async def sleep(delay):
            await original_sleep(delay)
            retrying.set()
            await release.wait()
        h['runtime'].ingress_sleep = sleep
        async def post(path, payload):
            if path == '/internal/chat/proposal-decision':
                attempts.append(payload.copy())
                if len(attempts) == 1:
                    raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        update = message(1, 100, text='confirm')
        update['message']['reply_to_message'] = {'message_id': 444}
        h['api'].incoming.put_nowait(update)
        try:
            await asyncio.wait_for(retrying.wait(), 1)
            if changed_scope:
                h['core'].scope['telegram'] = 'd'*32
            before = len([body for _, body in h['core'].posts if body.get('op') == 'connected'])
            h['api'].incoming.put_nowait(ConnectionError('synthetic native reconnect'))
            await until(lambda: len([body for _, body in h['core'].posts if body.get('op') == 'connected']) > before)
            release.set()
            if changed_scope:
                await until(lambda: h['replies']() == [UNREACHABLE])
                await until(lambda: any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates'))
                assert len(attempts) == 1
            else:
                await until(lambda: h['replies']() == ['scoped reply'])
                assert len(attempts) == 2 and attempts[0] == attempts[1]
                assert attempts[1]['native'] == '444'
                assert h['runtime'].sessions['telegram'] is current
        finally:
            release.set()


@pytest.mark.asyncio
async def test_reverification_does_not_renew_first_proven_unsent_retry_deadline():
    async with native('telegram', 'healthy') as h:
        current, baseline, attempts = h['runtime'].sessions['telegram'], h['core'].post, []
        async def post(path, payload):
            if path == '/internal/chat/proposal-decision':
                attempts.append(payload.copy())
                await current.telegram_connected('fixturebot', 12345)
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        update = message(1, 100, text='confirm')
        update['message']['reply_to_message'] = {'message_id': 444}
        h['api'].incoming.put_nowait(update)
        await until(lambda: h['replies']() == [UNREACHABLE])
        assert h['tick'][0] == 30
        assert 1 < len(attempts) < 12 and all(body == attempts[0] for body in attempts)


@pytest.mark.asyncio
async def test_live_adapter_without_authority_exhausts_unsent_notice_and_keeps_workers():
    async with native('telegram', 'healthy') as h:
        session = h['runtime'].sessions['telegram']
        baseline = h['core'].post
        async def post(path, payload):
            if path == MESSAGE and 'want_receipt' in payload:
                h['attempts'].append(payload.copy())
                session.authority = None
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        h['offer']()
        await until(lambda: h['replies']() == [UNREACHABLE])
        await until(lambda: any(params.get('offset') == 2 for method, params in h['api'].requests if method == 'getUpdates'))
        assert len(h['attempts']) == 1 and h['tick'][0] == pytest.approx(30)


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['telegram', 'slack'])
@pytest.mark.parametrize('failed_op', ['handshake', 'health'])
async def test_transient_refresh_failure_preserves_native_inflight_work(name, failed_op):
    async with native(name, 'blocked') as h:
        session = h['runtime'].sessions[name]
        adapter = session.channel
        h['offer']()
        await asyncio.wait_for(h['entered'].wait(), 1)
        baseline = h['core'].post
        async def post(path, payload):
            if payload.get('op') == failed_op:
                raise core_client.CoreUnavailable()
            return await baseline(path, payload)
        h['core'].post = post
        await h['runtime'].refresh()
        assert h['runtime'].sessions.get(name) is session
        assert session.channel is adapter and session.authority is not None
        h['release'].set()
        await until(lambda: h['replies']() == ['scoped reply'])
        assert len(h['attempts']) == len(h['admitted']) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['telegram', 'slack'])
@pytest.mark.parametrize('mode,notice', [('blocked_exhausted', UNREACHABLE), ('blocked_ambiguous', UNCERTAIN)])
async def test_refresh_outage_keeps_retry_or_ambiguous_notice_delivery_owned(name, mode, notice):
    async with native(name, mode) as h:
        session = h['runtime'].sessions[name]
        h['offer']()
        await asyncio.wait_for(h['entered'].wait(), 1)
        baseline = h['core'].post
        async def post(path, payload):
            if payload.get('op') in {'handshake', 'health'}:
                raise core_client.CoreUnavailable()
            return await baseline(path, payload)
        h['core'].post = post
        h['tick'][0] = 15
        await h['runtime'].refresh()
        assert h['runtime'].sessions.get(name) is session
        h['release'].set()
        await until(lambda: h['replies']() == [notice])
        if mode == 'blocked_ambiguous':
            assert len(h['attempts']) == len(h['admitted']) == 1
        else:
            assert not h['admitted'] and h['tick'][0] == 30
        assert not h['runtime'].healthy


@pytest.mark.asyncio
@pytest.mark.parametrize('error_type', [core_client.CoreRejected, core_client.StaleConfiguration])
@pytest.mark.parametrize('failed_op', ['handshake', 'health'])
async def test_authoritative_refresh_rejection_still_retires_native_session(error_type, failed_op):
    async with native('telegram', 'healthy') as h:
        baseline = h['core'].post
        async def post(path, payload):
            if payload.get('op') == failed_op:
                raise error_type()
            return await baseline(path, payload)
        h['core'].post = post
        await h['runtime'].refresh()
        assert 'telegram' not in h['runtime'].sessions


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['slack', 'whatsapp'])
@pytest.mark.parametrize('authority_state', ['reverified', 'none'])
async def test_early_ack_native_authority_loss_preserves_unsent_deadline_and_fixed_notice(name, authority_state):
    async with native(name, 'healthy') as h:
        session, baseline = h['runtime'].sessions[name], h['core'].post
        original_authority = session.authority.copy()
        async def post(path, payload):
            if path == MESSAGE and 'want_receipt' in payload and not h['attempts']:
                h['attempts'].append(payload.copy())
                session.authority = original_authority.copy() if authority_state == 'reverified' else None
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        h['offer']()
        expected = UNREACHABLE
        await until(lambda: h['replies']() == [expected])
        if authority_state == 'reverified':
            assert len(h['attempts']) == 1 and h['tick'][0] < 30
        else:
            assert len(h['attempts']) == 1 and h['tick'][0] == pytest.approx(30)


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['slack', 'whatsapp'])
@pytest.mark.parametrize('retirement', ['binding', 'quiesce', 'close'])
async def test_early_ack_authority_retirement_never_posts_or_notifies_old_binding(name, retirement):
    async with native(name, 'healthy') as h:
        session, baseline = h['runtime'].sessions[name], h['core'].post
        async def post(path, payload):
            if path == MESSAGE and 'want_receipt' in payload:
                h['attempts'].append(payload.copy())
                if retirement == 'binding':
                    session.authority = {**session.authority, 'installation_binding': 'd' * 32}
                elif retirement == 'quiesce':
                    await session.channel.quiesce()
                    session.authority = None
                else:
                    # Session replacement fences the old adapter before its stop yields.
                    h['runtime'].sessions.pop(name)
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        h['offer']()
        await until(lambda: h['attempts'])
        for _ in range(30):
            await asyncio.sleep(0)
        assert len(h['attempts']) == 1 and not h['replies']()
        if retirement == 'close':
            await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['slack', 'whatsapp'])
@pytest.mark.parametrize('rejected_op', ['connected', 'health'])
@pytest.mark.parametrize('rejection', [core_client.CoreRejected, core_client.StaleConfiguration, core_client.CoreUnavailable])
async def test_reverification_failure_distinguishes_rejection_from_transport_until_success(name, rejected_op, rejection):
    async with native(name, 'healthy') as h:
        session, baseline = h['runtime'].sessions[name], h['core'].post
        retrying, release = asyncio.Event(), asyncio.Event()
        original_sleep, reject = h['runtime'].ingress_sleep, [False]
        async def sleep(delay):
            await original_sleep(delay)
            retrying.set()
            await release.wait()
        h['runtime'].ingress_sleep = sleep
        async def post(path, payload):
            if payload.get('op') == rejected_op and reject[0]:
                raise rejection()
            if path == MESSAGE and payload.get('text') == 'one':
                h['attempts'].append(payload.copy())
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        h['runtime'].boot_supported = True
        h['offer']()
        try:
            await asyncio.wait_for(retrying.wait(), 1)
            reject[0] = True
            with pytest.raises(rejection):
                await session.connected({})
            assert session.authority is None
            release.set()
            await until(lambda: session.channel._work.size == 0)
            expected_notices = [UNREACHABLE] if rejection is core_client.CoreUnavailable else []
            assert len(h['attempts']) == 1 and h['replies']() == expected_notices
            # Only successful registration (including its Health) clears refusal.
            reject[0] = False
            await session.connected({})
            h['offer']('two', 2)
            await until(lambda: h['replies']() == expected_notices + ['scoped reply'])
            assert len(h['attempts']) == 2 and h['attempts'][1]['text'] == 'two'
        finally:
            release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['slack', 'whatsapp'])
async def test_definitive_rejection_during_fixed_notice_stops_later_native_attempts(name):
    async with native(name, 'healthy') as h:
        session, baseline, native_attempts = h['runtime'].sessions[name], h['core'].post, []
        async def post(path, payload):
            if payload.get('op') == 'connected':
                raise core_client.CoreRejected()
            if path == MESSAGE and 'want_receipt' in payload:
                h['attempts'].append(payload.copy())
                session.authority = None
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        async def fail_notice(channel, event, value):
            native_attempts.append(value)
            with pytest.raises(core_client.CoreRejected):
                await session.connected({})
            raise ConnectionError('synthetic native notice failure')
        session.reply = fail_notice
        h['offer']()
        await until(lambda: native_attempts)
        await until(lambda: session.channel._work.size == 0)
        assert native_attempts == [UNREACHABLE] and not h['replies']()
        assert len(h['attempts']) == 1


def channel_workers(channel):
    return {task for task in asyncio.all_tasks()
            if not task.done() and getattr(task.get_coro(), '__name__', '') == '_process'
            and task.get_coro().cr_frame.f_locals.get('self') is channel}


@pytest.mark.asyncio
async def test_four_slack_handler_abandons_keep_all_workers_and_next_message_answers():
    async with native('slack', 'healthy') as h:
        session, baseline = h['runtime'].sessions['slack'], h['core'].post
        workers = channel_workers(session.channel)
        assert len(workers) == 4
        reject, notices = [False], []
        async def post(path, payload):
            if payload.get('op') == 'connected' and reject[0]:
                raise core_client.CoreRejected()
            if path == MESSAGE and payload.get('text', '').startswith('abandon'):
                h['attempts'].append(payload.copy())
                session.authority = None
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        reply = session.reply
        async def fail_notice(channel, event, value):
            if event.text.startswith('abandon'):
                notices.append(value)
                reject[0] = True
                try:
                    with pytest.raises(core_client.CoreRejected):
                        await session.connected({})
                finally:
                    reject[0] = False
                raise ConnectionError('synthetic native notice failure')
            return await reply(channel, event, value)
        session.reply = fail_notice
        for number in range(1, 5):
            await session.connected({})
            frame = envelope('dm')
            frame['envelope_id'] = str(number)
            frame['payload']['event_id'] = 'EvAbandon' + str(number)
            frame['payload']['event'].update(text='abandon ' + str(number),
                                            channel='D0000010' + str(number), user='U0000010' + str(number))
            h['slack'].api.frames.put_nowait(frame)
            await until(lambda: len(notices) == number)
            await until(lambda: session.channel._work.size == 0)
        assert notices == [UNREACHABLE] * 4 and not h['replies']()
        assert channel_workers(session.channel) == workers
        await session.connected({})
        h['offer']('normal', 5)
        await until(lambda: h['replies']() == ['scoped reply'])
        assert channel_workers(session.channel) == workers
        assert len(h['attempts']) == 5  # Four unsent attempts, one newly admitted message.


@pytest.mark.asyncio
@pytest.mark.parametrize("threaded", [False, True])
async def test_two_early_acked_slack_dms_get_fixed_notices_during_core_outage_and_socket_reconnect(threaded):
    async with native('slack', 'healthy') as h:
        session, baseline = h['runtime'].sessions['slack'], h['core'].post
        retrying, release, reconnecting = asyncio.Event(), asyncio.Event(), asyncio.Event()
        outage = [True]
        async def post(path, payload):
            if payload.get('op') == 'connected' and outage[0]:
                reconnecting.set()
                raise core_client.CoreUnavailable()
            if path == MESSAGE and 'want_receipt' in payload and outage[0]:
                h['attempts'].append(payload.copy())
                raise core_client.CoreNotSent()
            return await baseline(path, payload)
        h['core'].post = post
        async def sleep(delay):
            h['tick'][0] += delay
            retrying.set()
            await release.wait()
            await asyncio.sleep(0)
        h['runtime'].ingress_sleep = sleep
        captured, sent_contexts = {}, []
        ack, send = h['slack'].api.ack, session.channel.send_ingress_failure
        async def checked_ack(key):
            # Snapshot ownership must exist before any early native ACK await.
            contexts = list(session.channel._admission_context.values())
            fresh = [context for context in contexts if all(context is not value for value in captured.values())]
            assert len(fresh) == 1
            captured[key] = fresh[0]
            await ack(key)
        async def checked_send(context):
            sent_contexts.append(context)
            await send(context)
        h['slack'].api.ack = checked_ack
        session.channel.send_ingress_failure = checked_send
        for number, text in [(1, 'one'), (2, 'two')]:
            frame = envelope('dm')
            frame['envelope_id'] = str(number)
            frame['payload']['event_id'] = 'EvFixed' + str(number)
            frame['payload']['event']['text'] = text
            if threaded:
                frame['payload']['event']['thread_ts'] = '2000.00000' + str(number)
            h['slack'].api.frames.put_nowait(frame)
        try:
            await asyncio.wait_for(retrying.wait(), 1)
            await until(lambda: h['slack'].api.acks == ['1', '2'])
            h['slack'].api.frames.put_nowait({'type': 'disconnect'})
            await until(lambda: not session.channel._peer.bound)
            h['slack'].retries.put_nowait(None)
            await asyncio.wait_for(reconnecting.wait(), 1)
            assert session.authority is None
            release.set()
            await until(lambda: h['replies']() == [UNREACHABLE, UNREACHABLE])
            assert not h['admitted'] and len(h['attempts']) == 1
            assert sent_contexts == [captured['1'], captured['2']]
            assert captured['1'] is not captured['2']
            assert [write.get('thread_ts') for write in h['slack'].api.writes] == (['2000.000001', '2000.000002'] if threaded else [None, None])
            assert session.channel._peer.bound is False
            assert session.channel._work.size == 0
            h['tick'][0] = 43
            outage[0] = False
            h['slack'].retries.put_nowait(None)
            await until(lambda: session.authority is not None)
            assert h['replies']() == [UNREACHABLE, UNREACHABLE]
        finally:
            release.set()


@pytest.mark.asyncio
async def test_retained_slack_notice_client_does_not_restore_pre_reconnect_button_authority():
    from ava_bot.channels.base import Button, Card, EXPIRED_CARD
    async with native('slack', 'healthy') as h:
        session = h['runtime'].sessions['slack']
        card = Card('action_review', (('Action', 'Update sample'),),
                    (Button('Confirm', 'confirm', 'e' * 32, 1, 'f' * 64),))
        await session.channel.send_card('D00000001', card)
        controls = next(block['elements'] for block in h['slack'].api.writes[-1]['blocks'] if 'elements' in block)
        press = envelope('bound-button')
        press['payload']['actions'][0].update(action_id='confirm', value=controls[0]['value'])
        press['payload']['channel']['id'] = 'D00000001'
        press['payload']['container']['channel_id'] = 'D00000001'
        before = h['slack'].api.auth_calls
        h['slack'].api.frames.put_nowait({'type': 'disconnect'})
        await until(lambda: not session.channel._peer.bound)
        h['slack'].retries.put_nowait(None)
        await until(lambda: h['slack'].api.auth_calls > before and session.channel._peer.bound)
        h['slack'].api.frames.put_nowait(press)
        await until(lambda: len(h['slack'].api.writes) == 2)
        assert h['slack'].api.writes[-1]['text'] == EXPIRED_CARD
        assert not h['attempts']
        assert not any(path == '/internal/chat/proposal-decision' for path, _ in h['core'].posts)


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['clock', 'ambiguous_message', 'accepted_message', 'accepted_redeem'])
async def test_slack_authority_loss_at_await_boundary_has_truthful_single_disposition(boundary, caplog):
    import logging
    from ava_bot.runtime import REDEEM
    caplog.set_level(logging.INFO)
    async with native('slack', 'healthy') as h:
        session, baseline = h['runtime'].sessions['slack'], h['core'].post
        entered, release, posted = asyncio.Event(), asyncio.Event(), []
        advance = h['runtime']._advance_clock
        async def paused_clock(*args):
            if boundary == 'clock':
                entered.set()
                await release.wait()
            return await advance(*args)
        h['runtime']._advance_clock = paused_clock
        async def post(path, payload):
            if path == REDEEM or (path == MESSAGE and 'want_receipt' in payload):
                posted.append((path, payload.copy()))
                if boundary != 'clock':
                    entered.set()
                    await release.wait()
                    if boundary == 'ambiguous_message':
                        raise core_client.CoreUnavailable()
            return await baseline(path, payload)
        h['core'].post = post
        h['offer']('avl_' + 'a' * 22 if boundary == 'accepted_redeem' else 'one')
        try:
            await asyncio.wait_for(entered.wait(), 1)
            await session.connected({})  # Same scope, new authority object while old await is pending.
            release.set()
            await until(lambda: session.channel._work.size == 0)
            assert not h['replies']()
            assert len(posted) == (0 if boundary == 'clock' else 1)
            dispositions = [record.getMessage() for record in caplog.records
                            if record.getMessage().startswith('Ingress abandoned:')]
            expected = ('AuthorityChanged' if boundary == 'clock' else
                        'AmbiguousOutcomeWithheld' if boundary == 'ambiguous_message' else 'ReplyAuthorityChanged')
            assert dispositions == ['Ingress abandoned: ' + expected + '.']
        finally:
            release.set()

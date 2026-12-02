# SPDX-License-Identifier: Elastic-2.0
"""Startup uses the existing health receipt before native admission."""
import asyncio

import pytest

from ava_bot.runtime import ChannelSession, Runtime
from ava_bot.channels.telegram import TelegramChannel
from ava_bot.tests.test_telegram import Api, message, until
from ava_bot.tests.test_slack import Harness, envelope


class Core:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.ok = True
        self.connected_entered = asyncio.Event()
        self.connected_release = asyncio.Event()
        self.connected_release.set()
        self.posts = []

    async def post(self, path, payload):
        self.posts.append(payload)
        if payload.get('op') == 'health':
            if any(p.get('op') == 'connected' for p in self.posts):
                self.connected_entered.set()
                await self.connected_release.wait()
            self.entered.set()
            await self.release.wait()
            return {'ok': self.ok}
        if payload.get('op') == 'connected':
            return {'first_connected_at': 100, 'installation_binding': 'a' * 32}
        raise AssertionError(payload)


def session(core, name, **factories):
    runtime = Runtime(core, clock=lambda: 100, **factories)
    runtime.boot_supported = True
    current = ChannelSession(runtime, name, '9' * 32, 1)
    runtime.sessions[name] = current
    return current


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['telegram', 'slack'])
async def test_native_arrival_during_registration_processed_once_after_receipt(name):
    core = Core()
    api = Api()
    harness = None
    if name == 'telegram':
        current = session(core, name, make_channel=lambda token, callback:
                          TelegramChannel(api=api, clock=lambda: 100, on_connected=callback))
        config = {'token': 'fixture'}
    else:
        def build(**kwargs):
            nonlocal harness
            harness = Harness(on_verified=kwargs['on_verified'])
            return harness.channel
        current = session(core, name, make_slack=build)
        config = {'app_token': 'fixture', 'bot_token': 'fixture'}
    if name == 'slack':
        core.connected_release.clear()
    seen = []
    async def handle(channel, event):
        assert core.release.is_set()
        assert current.authority is not None
        seen.append(event)
    current._handle = handle
    starting = asyncio.create_task(current.start(config))
    try:
        await asyncio.wait_for(core.entered.wait(), 1)
        if name == 'telegram':
            api.incoming.put_nowait(message(1, 100))
            assert not any(method == 'getUpdates' for method, _ in api.requests)
        else:
            assert not harness.api.acks
        assert not seen
        core.release.set()
        await starting
        if name == 'slack':
            await asyncio.wait_for(core.connected_entered.wait(), 1)
            harness.api.frames.put_nowait(envelope('dm'))
            assert not harness.api.acks
            assert not seen
            assert current.authority is None
            core.connected_release.set()
        await until(lambda: len(seen) == 1)
        await current.health()
        assert len(seen) == 1
        assert all(p['boot_id'] == current.boot_id for p in core.posts if p['op'] == 'health')
    finally:
        core.release.set()
        core.connected_release.set()
        await asyncio.gather(starting, return_exceptions=True)
        await current.close()


@pytest.mark.asyncio
async def test_rejected_registration_never_starts_and_next_start_recovers():
    core = Core()
    core.ok = False
    core.release.set()
    apis = []
    def build(token, callback):
        api = Api()
        apis.append(api)
        return TelegramChannel(api=api, clock=lambda: 100, on_connected=callback)
    current = session(core, 'telegram', make_channel=build)
    try:
        with pytest.raises(ConnectionError):
            await current.start({'token': 'fixture'})
        assert not apis[0].requests
        assert current.authority is None
        await current.close()
        core.ok = True
        await current.start({'token': 'fixture'})
        await until(lambda: current.authority is not None)
        assert apis[1].requests[0][0] == 'getMe'
    finally:
        await current.close()


@pytest.mark.asyncio
async def test_close_during_registration_does_not_start_old_adapter():
    core = Core()
    api = Api()
    current = session(core, 'telegram', make_channel=lambda token, callback:
                      TelegramChannel(api=api, on_connected=callback))
    starting = asyncio.create_task(current.start({'token': 'fixture'}))
    await asyncio.wait_for(core.entered.wait(), 1)
    closing = asyncio.create_task(current.close())
    core.release.set()
    await closing
    await asyncio.gather(starting, return_exceptions=True)
    assert not api.requests
    assert current.channel is None


@pytest.mark.asyncio
async def test_inline_start_callback_also_sees_registered_boot():
    from ava_bot.channels.base import ChannelHealth, Message
    core = Core()
    core.release.set()
    class Inline:
        def health(self):
            return ChannelHealth('connecting')
        async def start(self, handler):
            await self.callback('testbot', 123)
            await handler(Message('77', '77', None, 'hello'))
        async def stop(self):
            pass
    def build(token, callback):
        adapter = Inline()
        adapter.callback = callback
        return adapter
    current = session(core, 'telegram', make_channel=build)
    seen = []
    async def handle(channel, event):
        assert current.authority is not None
        assert [p['op'] for p in core.posts] == ['health', 'connected', 'health']
        seen.append(event)
    current._handle = handle
    try:
        await current.start({'token': 'fixture'})
        assert len(seen) == 1
    finally:
        await current.close()


@pytest.mark.asyncio
async def test_cancellation_during_registration_never_opens_transport():
    core = Core()
    api = Api()
    current = session(core, 'telegram', make_channel=lambda token, callback:
                      TelegramChannel(api=api, on_connected=callback))
    starting = asyncio.create_task(current.start({'token': 'fixture'}))
    await asyncio.wait_for(core.entered.wait(), 1)
    starting.cancel()
    core.release.set()
    with pytest.raises(asyncio.CancelledError):
        await starting
    await current.close()
    assert not api.requests
    assert current.authority is None


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['reject', 'cancel', 'shutdown'])
async def test_connected_registration_gates_poll_and_authority(failure):
    core = Core()
    core.release.set()
    core.connected_release.clear()
    api = Api()
    current = session(core, 'telegram', make_channel=lambda token, callback:
                      TelegramChannel(api=api, on_connected=callback))
    try:
        await current.start({'token': 'fixture'})
        await asyncio.wait_for(core.connected_entered.wait(), 1)
        assert current.authority is None
        assert [method for method, _ in api.requests] == ['getMe']
        if failure == 'reject':
            core.ok = False
            core.connected_release.set()
            await until(lambda: current.channel.health().state == 'reconnecting')
            assert current.authority is None
            assert [method for method, _ in api.requests] == ['getMe']
        elif failure == 'shutdown':
            current.runtime.stopping = True
            core.connected_release.set()
            await until(lambda: current.channel.health().state == 'reconnecting')
            assert current.authority is None
            assert [method for method, _ in api.requests] == ['getMe']
        else:
            closing = asyncio.create_task(current.close())
            core.connected_release.set()
            await closing
            assert current.authority is None
            assert [method for method, _ in api.requests] == ['getMe']
    finally:
        core.connected_release.set()
        await current.close()


@pytest.mark.asyncio
async def test_connected_failure_retries_before_consuming_queued_update():
    core = Core()
    core.release.set()
    core.connected_release.clear()
    api = Api()
    retries = asyncio.Queue()
    current = session(core, 'telegram', make_channel=lambda token, callback:
                      TelegramChannel(api=api, clock=lambda: 100,
                                      on_connected=callback, sleep=lambda _: retries.get()))
    seen = []
    async def handle(channel, event):
        assert current.authority is not None
        seen.append(event)
    current._handle = handle
    try:
        await current.start({'token': 'fixture'})
        await asyncio.wait_for(core.connected_entered.wait(), 1)
        api.incoming.put_nowait(message(1, 100))
        core.ok = False
        core.connected_release.set()
        await until(lambda: current.channel.health().state == 'reconnecting')
        assert not seen
        assert not any(method == 'getUpdates' for method, _ in api.requests)
        core.ok = True
        retries.put_nowait(None)
        await until(lambda: len(seen) == 1)
        assert len([p for p in core.posts if p['op'] == 'connected']) == 2
        assert current.channel.health().state == 'ready'
    finally:
        await current.close()


@pytest.mark.asyncio
async def test_periodic_health_failure_replaces_only_failed_channel_cache_boot():
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    core = MultiCore()
    baseline = core.post
    fail = False
    async def post(path, payload):
        if fail and payload.get('op') == 'health' and payload.get('channel') == 'telegram':
            raise ConnectionError('synthetic health failure')
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        return result
    core.post = post
    builder = Builder()
    runtime = Runtime(core, make_channel=builder.telegram, make_slack=builder.slack,
                      make_evolution=builder.whatsapp, clock=lambda: 100)
    try:
        await runtime.refresh()
        old = runtime.sessions['telegram']
        slack = runtime.sessions['slack']
        await builder.adapters['telegram'].connect()
        await builder.adapters['slack'].connect()
        old_boot = old.boot_id
        slack_boot = slack.boot_id
        fail = True
        await runtime.refresh()
        assert 'telegram' not in runtime.sessions
        assert old.channel is None
        fail = False
        await runtime.refresh()
        fresh = runtime.sessions['telegram']
        assert fresh.boot_id != old_boot
        assert runtime.sessions['slack'] is slack
        assert slack.boot_id == slack_boot
        health = [p for _, p in core.posts if p.get('op') == 'health' and p['channel'] == 'telegram']
        assert health[-1]['boot_id'] == fresh.boot_id
        await fresh.health()
        assert fresh.boot_id == health[-1]['boot_id']
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('name,loses_cache', [('telegram', False), ('slack', True), ('whatsapp', True)])
async def test_reverified_connection_rotates_only_lost_native_cache(name, loses_cache):
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    core = MultiCore()
    baseline = core.post
    async def post(path, payload):
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        return result
    core.post = post
    builder = Builder()
    runtime = Runtime(core, make_channel=builder.telegram, make_slack=builder.slack,
                      make_evolution=builder.whatsapp, clock=lambda: 100)
    try:
        await runtime.refresh()
        current = runtime.sessions[name]
        await builder.adapters[name].connect()
        first_boot = current.boot_id
        await current.health()
        assert current.boot_id == first_boot
        await builder.adapters[name].connect()
        assert (current.boot_id != first_boot) is loses_cache
        health = [p for _, p in core.posts if p.get('op') == 'health' and p['channel'] == name]
        assert health[-1]['boot_id'] == current.boot_id
        assert current.authority is not None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_periodic_health_finishes_before_reconnect_can_publish_new_boot():
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    core = MultiCore()
    baseline = core.post
    delayed = asyncio.Event()
    release = asyncio.Event()
    delay_next = False
    accepted = []
    async def post(path, payload):
        nonlocal delay_next
        if payload.get('op') == 'health' and payload.get('channel') == 'slack':
            if delay_next:
                delay_next = False
                delayed.set()
                await release.wait()
            accepted.append(payload['boot_id'])
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        return result
    core.post = post
    builder = Builder()
    runtime = Runtime(core, make_channel=builder.telegram, make_slack=builder.slack,
                      make_evolution=builder.whatsapp, clock=lambda: 100)
    periodic = reconnect = None
    try:
        await runtime.refresh()
        current = runtime.sessions['slack']
        await builder.adapters['slack'].connect()
        old = current.boot_id
        delay_next = True
        periodic = asyncio.create_task(current.health())
        await asyncio.wait_for(delayed.wait(), 1)
        reconnect = asyncio.create_task(builder.adapters['slack'].connect())
        for _ in range(10):
            await asyncio.sleep(0)
        assert not reconnect.done()
        assert current.boot_id == old
        release.set()
        await asyncio.gather(periodic, reconnect)
        assert current.boot_id != old
        assert accepted[-2:] == [old, current.boot_id]
    finally:
        release.set()
        await asyncio.gather(*(t for t in (periodic, reconnect) if t), return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_report", [False, True])
async def test_closed_session_drains_queued_health_before_successor_and_blocks_callbacks(cancel_report):
    core = Core()
    core.release.set()
    api = Api()
    current = session(core, 'telegram', make_channel=lambda token, callback:
                      TelegramChannel(api=api, clock=lambda: 100, on_connected=callback))
    await current.start({'token': 'fixture'})
    await until(lambda: current.authority is not None)
    core.entered.clear()
    core.release.clear()
    reporting = asyncio.create_task(current.health())
    await asyncio.wait_for(core.entered.wait(), 1)
    late_reporting = asyncio.create_task(current.health())
    if cancel_report:
        reporting.cancel()
    closing = asyncio.create_task(current.close())
    try:
        for _ in range(10):
            await asyncio.sleep(0)
        assert not closing.done()
        if cancel_report:
            reporting.cancel()
            await asyncio.sleep(0)
            assert not reporting.done()
        core.release.set()
        outcomes = await asyncio.gather(reporting, closing, return_exceptions=True)
        if cancel_report:
            assert isinstance(outcomes[0], asyncio.CancelledError)
        await late_reporting
        count = len(core.posts)
        await current.health()
        await current.qr(None)
        with pytest.raises(ValueError, match='expired_channel'):
            await current.telegram_connected('testbot', 123)
        assert len(core.posts) == count
    finally:
        core.release.set()
        await asyncio.gather(reporting, late_reporting, closing, return_exceptions=True)
        await current.close()


@pytest.mark.asyncio
async def test_supervisor_bounds_undrained_health_without_replacing_runtime(monkeypatch, tmp_path):
    from ava_bot.supervisor import Supervisor
    core = Core()
    api = Api()
    current = session(core, 'telegram', make_channel=lambda token, callback:
                      TelegramChannel(api=api, on_connected=callback))
    runtime = current.runtime
    async def refresh():
        await current.start({'token': 'fixture'})
    runtime.refresh = refresh
    class Lifecycle:
        async def poll(self, runtime):
            pass
    runtime.lifecycle = Lifecycle()
    stop = asyncio.Event()
    real_wait = asyncio.wait
    pending_channels = []
    async def deadline(tasks, **kwargs):
        if kwargs.get('timeout') == 15:
            pending_channels.extend(tasks)
            return set(), set(tasks)
        return await real_wait(tasks, **kwargs)
    fatal_codes = []
    supervisor = Supervisor(runtime.run, alive=tmp_path/'alive', status=tmp_path/'status',
                            fatal=fatal_codes.append)
    monkeypatch.setattr('ava_bot.supervisor.asyncio.wait', deadline)
    running = asyncio.create_task(supervisor.run(stop))
    try:
        await asyncio.wait_for(core.entered.wait(), 1)
        stop.set()
        with pytest.raises(RuntimeError, match='channels_shutdown_timeout'):
            await running
        assert fatal_codes == [1]
        assert supervisor.states['channels']['restarts'] == 0
        assert not api.requests
        assert current.authority is None
    finally:
        core.release.set()
        await asyncio.gather(*pending_channels, return_exceptions=True)
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.asyncio
async def test_clock_status_precedes_handshake_logs_once_and_survives_package_restart(tmp_path, monkeypatch, caplog):
    import json
    from ava_bot.pairing import BotPairing
    from ava_bot.supervisor import Supervisor
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    state, public = tmp_path/'private', tmp_path/'public'
    state.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    pairing = BotPairing(state=state, public=public)
    pairing.ensure()
    clock = [110_000_000_001]
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: clock[0])
    class ClockCore(MultiCore):
        reject_handshake = False
        observe_install = staticmethod(pairing.observe_install)
        clock_diagnostic = staticmethod(pairing.clock_diagnostic)
        async def post(self, path, payload):
            if payload.get('op') == 'handshake' and self.reject_handshake:
                from ava_bot.core_client import CoreRejected
                raise CoreRejected()
            if payload.get('op') == 'health':
                pairing.signed_json('POST', path, payload)
            result = await super().post(path, payload)
            if payload.get('op') == 'handshake':
                result['features'] = ['call_boot_id']
            return result
    core = ClockCore()
    core.channels = {'telegram': core.channels['telegram']}
    builder = Builder()
    runtime = Runtime(core, make_channel=builder.telegram, clock=lambda: clock[0]//1_000_000_000)
    await runtime.refresh()
    await builder.adapters['telegram'].connect()
    await runtime.close()
    runtime = Runtime(core, make_channel=builder.telegram, clock=lambda: clock[0]//1_000_000_000)
    clock[0] = 70_000_000_001
    try:
        before = len(core.posts)
        await runtime.refresh()
        await runtime.refresh()
        assert len(core.posts) == before  # Even an unauthenticatable handshake is not attempted.
        assert not runtime.sessions
        assert runtime.clock_status == {'reason': 'clock_moved_back', 'install_id': '9'*32,
                                        'resume_at': 81, 'observed_at': 70}
        warnings = [record for record in caplog.records if 'server clock moved back' in record.message.lower()]
        assert len(warnings) == 1 and '9'*32 not in warnings[0].message
        supervisor = Supervisor(None, status=tmp_path/'status.json', channel_diagnostic=lambda: runtime.clock_status)
        supervisor.publish()
        assert json.loads((tmp_path/'status.json').read_text())['channels']['clock'] == runtime.clock_status
        # Local half-window recovery can precede Core's independent startup floor.
        core.reject_handshake = True
        clock[0] = 81_000_000_001
        await runtime.refresh()
        assert runtime.clock_status['observed_at'] == 81
        assert not runtime.sessions
        core.reject_handshake = False
        clock[0] = 111_000_000_001
        await runtime.refresh()
        assert runtime.clock_status is None
        supervisor.publish()
        assert 'clock' not in json.loads((tmp_path/'status.json').read_text())['channels']
        assert runtime.sessions['telegram'].channel is not None
        clock[0] = 70_000_000_001
        await runtime.refresh()
        assert len([record for record in caplog.records if 'server clock moved back' in record.message.lower()]) == 2
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_clock_failure_quiesces_ready_sibling_before_refresh_finishes():
    from ava_bot.pairing import ClockMovedBack
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    fault_seen, release, sibling_waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    core = MultiCore()
    baseline = core.post
    fault = False
    async def post(path, payload):
        if fault and payload.get('op') == 'health':
            if payload.get('channel') == 'slack':
                await sibling_waiting.wait()
                raise ClockMovedBack(81_000_000_000)
            if payload.get('channel') == 'whatsapp':
                sibling_waiting.set()
                await release.wait()
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        return result
    core.post = post
    api, builder = Api(), Builder()
    runtime = Runtime(core, make_channel=lambda token, callback:
                      TelegramChannel(api=api, clock=lambda: 100, on_connected=callback),
                      make_slack=builder.slack, make_evolution=builder.whatsapp, clock=lambda: 100)
    refreshing = None
    try:
        await runtime.refresh()
        await until(lambda: runtime.sessions['telegram'].authority is not None)
        current = runtime.sessions['telegram']
        native = current.channel
        seen = []
        async def handle(channel, event):
            seen.append(event)
        current._handle = handle
        note = runtime._note_clock
        def observed(diagnostic):
            note(diagnostic)
            fault_seen.set()
        runtime._note_clock = observed
        fault = True
        refreshing = asyncio.create_task(runtime.refresh())
        await asyncio.wait_for(fault_seen.wait(), 1)
        assert native._quiescing
        assert not refreshing.done()
        api.incoming.put_nowait(message(1, 100))
        for _ in range(10):
            await asyncio.sleep(0)
        assert not seen
        assert not any(params.get('offset') == 2 for method, params in api.requests if method == 'getUpdates')
        release.set()
        await refreshing
        assert not runtime.sessions
        assert current.authority is None
        fault = False
        await runtime.refresh()
        fresh = runtime.sessions['telegram']
        fresh._handle = handle
        # Telegram redelivers the same unacknowledged update on the new poll.
        api.incoming.put_nowait(message(1, 100))
        await until(lambda: len(seen) == 1)
        await fresh.channel.drain()
        assert any(params.get('offset') == 2 for method, params in api.requests if method == 'getUpdates')
    finally:
        release.set()
        if refreshing is not None:
            await asyncio.gather(refreshing, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
async def test_recovered_clock_reason_clears_despite_unrelated_channel_failure():
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    core, builder = MultiCore(), Builder()
    baseline = core.post
    async def post(path, payload):
        if payload.get('op') == 'health' and payload.get('channel') == 'slack':
            raise ConnectionError('unrelated transport outage')
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        return result
    core.post = post
    runtime = Runtime(core, make_channel=builder.telegram, make_slack=builder.slack,
                      make_evolution=builder.whatsapp, clock=lambda: 100)
    runtime.clock_status = {'reason': 'clock_moved_back', 'install_id': '9'*32, 'resume_at': 81, 'observed_at': 70}
    try:
        await runtime.refresh()
        assert runtime.clock_status is None
        assert 'telegram' in runtime.sessions and 'slack' not in runtime.sessions
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['telegram', 'slack'])
async def test_advancing_clock_preserves_recent_preboot_and_registration_gap_updates(name):
    import copy
    core, api, clock = Core(), Api(), [100]
    harness = None
    if name == 'telegram':
        current = session(core, name, make_channel=lambda token, callback:
            TelegramChannel(api=api, clock=lambda: clock[0], on_connected=callback))
        config = {'token': 'fixture'}
    else:
        def build(**kwargs):
            nonlocal harness
            harness = Harness(on_verified=kwargs['on_verified'])
            connect = harness.api.connect
            async def provider_connect():
                await connect()  # Slack hello precedes queued provider envelopes.
                stale = copy.deepcopy(envelope('dm'))
                stale['envelope_id'] = 'stale'
                stale['payload'].update(event_id='EvOld', event_time=1999)
                stale['payload']['event']['ts'] = '1999.000001'
                harness.api.frames.put_nowait(stale)
                harness.api.frames.put_nowait(envelope('dm'))  # Arrived at2001 during registration.
            harness.api.connect = provider_connect
            return harness.channel
        current = session(core, name, make_slack=build)
        config = {'app_token': 'fixture', 'bot_token': 'fixture'}
    seen = []
    async def handle(channel, event):
        assert current.authority is not None
        seen.append(event)
    current._handle = handle
    starting = asyncio.create_task(current.start(config))
    try:
        await asyncio.wait_for(core.entered.wait(), 1)
        if name == 'telegram':
            api.incoming.put_nowait(message(1, 99, text='stale'))
            api.incoming.put_nowait(message(2, 101, text='gap'))
            clock[0] = 102
        else:
            harness.now = 2002
        core.release.set()
        await starting
        if name == 'telegram':
            await until(lambda: any(params.get('offset') == 3 for method, params in api.requests if method == 'getUpdates'))
        else:
            await until(lambda: harness.api.acks == ['stale', 'dm'])
        await current.channel.drain()
        assert [event.text for event in seen] == (['stale', 'gap'] if name == 'telegram' else ['fixture', 'fixture'])
    finally:
        core.release.set()
        await asyncio.gather(starting, return_exceptions=True)
        await current.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('same_scope', [True, False])
async def test_registration_retry_recreates_adapter_without_losing_its_pending_gap(monkeypatch, same_scope):
    from ava_bot.tests.test_multi_runtime import Core as MultiCore
    core, api, clock, seen = MultiCore(), Api(), [100], []
    core.channels = {'telegram': core.channels['telegram']}
    baseline, reject, generation = core.post, True, 3
    async def post(path, payload):
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
            result['generation'] = generation
        if payload.get('op') == 'health' and reject:
            return {'ok': False}
        return result
    core.post = post
    async def handle(current, channel, event):
        assert current.authority is not None
        seen.append(event)
    monkeypatch.setattr(ChannelSession, '_handle', handle)
    runtime = Runtime(core, make_channel=lambda token, callback:
        TelegramChannel(api=api, clock=lambda: clock[0], on_connected=callback), clock=lambda: clock[0])
    try:
        await runtime.refresh()
        assert not runtime.sessions and not api.requests
        api.incoming.put_nowait(message(1, 99, text='stale'))
        api.incoming.put_nowait(message(2, 101, text='gap'))
        api.incoming.put_nowait(message(3, 103, text='current'))
        clock[0], reject = 102, False
        if not same_scope:
            generation = 4
        await runtime.refresh()
        await until(lambda: any(params.get('offset') == 4 for method, params in api.requests if method == 'getUpdates'))
        await runtime.sessions['telegram'].channel.drain()
        assert [event.text for event in seen] == ['stale', 'gap', 'current']
        # Recent ordinary backlog still needs current processing authorization;
        # only the transport cutoff is retained for the exact configuration.
        assert runtime.sessions['telegram'].channel._prepared_activation == (100 if same_scope else 102)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_direct_adapter_start_without_registration_hook_keeps_original_cutoff():
    api, clock, seen = Api(), [100], []
    channel = TelegramChannel(api=api, clock=lambda: clock[0])
    clock[0] = 102
    async def handle(event):
        seen.append(event)
    await channel.start(handle)
    try:
        api.incoming.put_nowait(message(1, 101, text='before direct start'))
        api.incoming.put_nowait(message(2, 103, text='after direct start'))
        await until(lambda: any(params.get('offset') == 3 for method, params in api.requests if method == 'getUpdates'))
        await channel.drain()
        assert [event.text for event in seen] == ['after direct start']
    finally:
        await channel.stop()


@pytest.mark.asyncio
async def test_slack_registration_retry_preserves_gap_envelope_across_adapter_recreation(monkeypatch):
    import copy
    from ava_bot.tests.test_multi_runtime import Core as MultiCore
    core, clock, seen = MultiCore(), [2000], []
    core.channels = {'slack': {'generation': 7, 'app_token': 'fixture', 'bot_token': 'fixture'}}
    baseline, reject, adapters = core.post, True, []
    async def post(path, payload):
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        if payload.get('op') == 'health' and reject:
            return {'ok': False}
        return result
    core.post = post
    def build(**kwargs):
        harness = Harness(on_verified=kwargs['on_verified'])
        harness.now = clock[0]
        adapters.append(harness)
        connect = harness.api.connect
        async def provider_connect():
            await connect()
            stale = copy.deepcopy(envelope('dm'))
            stale['envelope_id'] = 'stale'
            stale['payload'].update(event_id='EvOld', event_time=1999)
            stale['payload']['event']['ts'] = '1999.000001'
            harness.api.frames.put_nowait(stale)
            harness.api.frames.put_nowait(envelope('dm'))
        harness.api.connect = provider_connect
        return harness.channel
    async def handle(current, channel, event):
        assert current.authority is not None
        seen.append(event)
    monkeypatch.setattr(ChannelSession, '_handle', handle)
    runtime = Runtime(core, make_slack=build, clock=lambda: clock[0])
    try:
        await runtime.refresh()
        assert not runtime.sessions and not adapters[0].api.acks
        clock[0], reject = 2002, False
        await runtime.refresh()
        await until(lambda: adapters[1].api.acks == ['stale', 'dm'])
        await runtime.sessions['slack'].channel.drain()
        assert [event.text for event in seen] == ['fixture', 'fixture']
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('damage,reason,repair', [('missing', 'health_time_missing', 'validated_marker'), ('marker', 'health_time_corrupt', 'private_backup')])
async def test_signing_metadata_status_blocks_all_ingress_and_reports_fixed_local_reason(tmp_path, monkeypatch, damage, reason, repair):
    import json
    from ava_bot.pairing import BotPairing
    from ava_bot.supervisor import Supervisor
    from ava_bot.tests.test_multi_runtime import Builder, Core as MultiCore
    state, public = tmp_path/'private', tmp_path/'public'
    state.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    pairing = BotPairing(state=state, public=public)
    pairing.ensure()
    clock = [110_000_000_001]
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: clock[0])
    class LocalCore(MultiCore):
        observe_install = staticmethod(pairing.observe_install)
        clock_diagnostic = staticmethod(pairing.clock_diagnostic)
        signing_diagnostic = staticmethod(pairing.signing_diagnostic)
        async def post(self, path, payload):
            if payload.get('op') == 'health':
                pairing.signed_json('POST', path, payload)
            result = await super().post(path, payload)
            if payload.get('op') == 'handshake':
                result['features'] = ['call_boot_id']
            return result
    core, builder = LocalCore(), Builder()
    runtime = Runtime(core, make_channel=builder.telegram, make_slack=builder.slack,
                      make_evolution=builder.whatsapp, clock=lambda: 110)
    try:
        await runtime.refresh()
        floor, marker = state/('health-time.'+'9'*32), state/('health-time-initialized.'+'9'*32)
        original = marker.read_bytes()
        clock[0] = 70_000_000_001
        await runtime.refresh()
        assert runtime.clock_status is not None
        if damage == 'missing':
            floor.unlink()
        else:
            marker.write_bytes(b'broken')
        count = len(core.posts)
        await runtime.refresh()
        await runtime.refresh()
        assert len(core.posts) == count
        assert not runtime.sessions
        assert runtime.signing_status == {'reason': reason, 'repair': repair, 'install_id': '9'*32, 'observed_at': 70}
        assert not runtime.healthy
        assert runtime.clock_status is None
        supervisor = Supervisor(None, status=tmp_path/'status', channel_signing_diagnostic=lambda: runtime.signing_status,
                                channel_diagnostic=lambda: runtime.clock_status)
        supervisor.publish()
        assert json.loads((tmp_path/'status').read_text())['channels']['signing'] == runtime.signing_status
        if damage == 'missing':
            pairing.repair_health_time('9'*32)
        else:
            marker.write_bytes(original)
        clock[0] = 111_000_000_001
        await runtime.refresh()
        assert runtime.signing_status is None
        supervisor.publish()
        assert 'signing' not in json.loads((tmp_path/'status').read_text())['channels']
        assert len(runtime.sessions) == 3
    finally:
        await runtime.close()

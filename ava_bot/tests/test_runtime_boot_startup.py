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

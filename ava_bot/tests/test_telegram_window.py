# SPDX-License-Identifier: Elastic-2.0
"""A retaining Bot API peer exercises cumulative offsets and concurrent conversations."""
import asyncio

import pytest

from ava_bot.channels.telegram import TelegramChannel
from ava_bot.tests.test_telegram import message, until


class RetainingAPI:
    def __init__(self):
        self.updates = {}
        self.acked = []
        self.requests = []
        self.sent = []
        self.changed = asyncio.Event()
        self.fail_ack_once = False

    def offer(self, uid, room=77):
        update = message(uid, 100, text=str(uid))
        update['message']['chat']['id'] = room
        update['message']['from']['id'] = room
        self.updates[uid] = update
        self.changed.set()

    async def call(self, method, **params):
        if method == 'getMe':
            return {'is_bot': True, 'id': 12345, 'username': 'fixturebot'}
        if method == 'getUpdates':
            self.requests.append(params.copy())
            offset = params.get('offset', 0)
            if self.fail_ack_once and any(uid < offset for uid in self.updates):
                self.fail_ack_once = False
                raise ConnectionError('synthetic native acknowledgement failure')
            for uid in sorted(list(self.updates)):
                if uid < offset:
                    self.acked.append(uid)
                    del self.updates[uid]
            if not self.updates and params['timeout']:
                self.changed.clear()
                try:
                    async with asyncio.timeout(.02):
                        await self.changed.wait()
                except TimeoutError:
                    pass
            return [self.updates[uid] for uid in sorted(self.updates) if uid >= offset][:params['limit']]
        if method == 'sendMessage':
            self.sent.append(params)
            return {'chat': {'id': int(params['chat_id'])}, 'message_id': len(self.sent)}
        if method == 'answerCallbackQuery':
            return True
        raise AssertionError(method)

    async def close(self):
        pass


def channel(api):
    return TelegramChannel(api=api, clock=lambda: 100, sleep=lambda _: asyncio.sleep(0))


@pytest.mark.asyncio
async def test_slow_telegram_chats_run_concurrently_and_observed_gaps_preserve_ack_frontier():
    api = RetainingAPI()
    native = channel(api)
    entered = {uid: asyncio.Event() for uid in (10, 30, 40)}
    release = {uid: asyncio.Event() for uid in entered}
    calls = []
    async def handle(event):
        uid = int(event.text)
        calls.append(uid)
        entered[uid].set()
        await release[uid].wait()
        await native.send_text(event.conversation, 'answered ' + event.text)
    api.offer(10, 77)
    api.offer(30, 88)
    api.offer(40, 77)
    await native.start(handle)
    try:
        await asyncio.wait_for(asyncio.gather(entered[10].wait(), entered[30].wait()), 1)
        assert not entered[40].is_set()  # Same conversation remains ordered.
        release[30].set()
        await until(lambda: len(api.sent) == 1)
        assert not api.acked
        assert all(params.get('offset', 0) <= 10 for params in api.requests)
        release[10].set()
        await until(lambda: set(api.acked) == {10, 30})
        await asyncio.wait_for(entered[40].wait(), 1)
        assert 40 not in api.acked  # Numeric gaps are legal; only observed terminal prefix advances.
        release[40].set()
        await until(lambda: set(api.acked) == {10, 30, 40})
        assert calls == [10, 30, 40]
    finally:
        for event in release.values():
            event.set()
        await native.stop()


@pytest.mark.asyncio
async def test_business_terminal_mark_is_not_ack_ready_and_inflight_poll_duplicates_do_not_redispatch():
    api = RetainingAPI()
    native = channel(api)
    entered, release = {uid: asyncio.Event() for uid in (10, 20)}, {uid: asyncio.Event() for uid in (10, 20)}
    calls = []
    async def handle(event):
        uid = int(event.text)
        calls.append(uid)
        native.mark_ingress_terminal(event)  # Business is terminal; notice work is still pending.
        entered[uid].set()
        await release[uid].wait()
    api.offer(10, 77)
    api.offer(20, 88)
    await native.start(handle)
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered.values())), 1)
        await until(lambda: len(api.requests) >= 3)
        assert calls == [10, 20] and not api.acked
        release[10].set()
        await until(lambda: api.acked == [10])
        assert all(params.get('offset', 0) <= 20 for params in api.requests)
        release[20].set()
        await until(lambda: api.acked == [10, 20])
        assert calls == [10, 20]
    finally:
        for event in release.values():
            event.set()
        await native.stop()


@pytest.mark.asyncio
async def test_restart_redelivers_unhandled_update_after_confirmed_prefix_only():
    api = RetainingAPI()
    native = channel(api)
    pending = asyncio.Event()
    async def handle(event):
        if event.text == '20':
            pending.set()
            await asyncio.Event().wait()
    api.offer(10, 77)
    api.offer(20, 88)
    await native.start(handle)
    await asyncio.wait_for(pending.wait(), 1)
    await until(lambda: api.acked == [10])
    await native.stop()
    assert set(api.updates) == {20}
    restarted, completed = channel(api), []
    async def recovered(event):
        completed.append(event.text)
    await restarted.start(recovered)
    try:
        await until(lambda: api.acked == [10, 20])
        assert completed == ['20']
    finally:
        await restarted.stop()


@pytest.mark.asyncio
async def test_native_ack_failure_retries_frontier_without_repeating_handlers():
    api = RetainingAPI()
    api.fail_ack_once = True
    native, completed = channel(api), []
    async def handle(event):
        completed.append(event.text)
    api.offer(10, 77)
    api.offer(30, 88)
    await native.start(handle)
    try:
        await until(lambda: set(api.acked) == {10, 30})
        assert completed == ['10', '30']
    finally:
        await native.stop()


@pytest.mark.asyncio
async def test_advancing_clock_restart_preserves_unaccepted_same_bot_update():
    api, clock, entered = RetainingAPI(), [100], asyncio.Event()
    first = TelegramChannel(api=api, clock=lambda: clock[0])
    async def blocked(event):
        entered.set()
        await asyncio.Event().wait()  # No Core acceptance before the process stops.
    api.offer(10, 77)
    await first.start(blocked)
    await asyncio.wait_for(entered.wait(), 1)
    await first.stop()
    assert not api.acked
    clock[0] = 110
    restarted, handled = TelegramChannel(api=api, clock=lambda: clock[0]), []
    restarted.registration_accepted()  # Same configured boot has been accepted by Core.
    async def recovered(event):
        handled.append(event.text)
    await restarted.start(recovered)
    try:
        await until(lambda: api.acked == [10])
        assert handled == ['10']
    finally:
        await restarted.stop()


@pytest.mark.asyncio
async def test_telegram_burst_backpressures_without_dropping_or_blocking_other_conversation():
    api, release, handled = RetainingAPI(), asyncio.Event(), []
    native = channel(api)
    async def handle(event):
        if event.conversation == '77':
            await release.wait()
        handled.append(int(event.text))
    for uid in range(1, 9):
        api.offer(uid, 77)
    api.offer(20, 88)
    await native.start(handle)
    try:
        await until(lambda: 20 in handled)
        assert not api.acked
        assert native._work.sender_counts['77'] <= 4
        count = len(api.requests)
        await asyncio.sleep(.05)
        assert len(api.requests) - count <= 3  # Duplicate polling is coalesced, not a busy loop.
        release.set()
        await until(lambda: set(api.acked) == set(range(1, 9)) | {20})
        assert [uid for uid in handled if uid != 20] == list(range(1, 9))
    finally:
        release.set()
        await native.stop()


@pytest.mark.asyncio
async def test_native_window_capacity_retains_all_unadmitted_work_and_stops_cleanly():
    api, entered = RetainingAPI(), asyncio.Event()
    native = channel(api)
    async def handle(event):
        entered.set()
        await asyncio.Event().wait()
    for uid in range(1, 106):
        api.offer(uid, 1000 + uid)
    await native.start(handle)
    await asyncio.wait_for(entered.wait(), 1)
    try:
        await until(lambda: native._work.size == 64)
        assert len(native._peer._updates) == 100
        assert native._work.size <= 64 and all(count <= 4 for count in native._work.sender_counts.values())
        assert not api.acked and 101 not in native._peer._updates
        assert all(not state[1] for state in native._peer._updates.values())
        before = len(api.requests)
        await asyncio.sleep(.05)
        assert len(api.requests) - before <= 1
        await native.quiesce()
    finally:
        await native.stop()
    assert not api.acked and len(api.updates) == 105


@pytest.mark.asyncio
async def test_full_terminal_window_retries_failed_flush_without_new_updates():
    api = RetainingAPI()
    native = channel(api)
    # Exercise the native frontier directly: all handlers have finished, so no
    # later worker can wake a receiver blocked at the full-window bound.
    await native._peer.connect()
    for uid in range(1, 101):
        api.offer(uid, uid + 1000)
    await native._peer._poll(0)
    native._peer.pending.clear()
    for state in native._peer._updates.values():
        state[1] = True
    api.fail_ack_once = True
    with pytest.raises(ConnectionError):
        await native._peer._poll(0)
    receiver = asyncio.create_task(native._peer.receive())
    try:
        await until(lambda: len(api.acked) == 100 and not native._peer._updates)
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        await native._peer.close()


@pytest.mark.asyncio
async def test_restart_may_redeliver_completed_higher_update_behind_unhandled_frontier():
    api, blocked, handled = RetainingAPI(), asyncio.Event(), []
    first = channel(api)
    async def handle(event):
        if event.text == '10':
            blocked.set()
            await asyncio.Event().wait()
        handled.append(event.text)
    api.offer(10, 77)
    api.offer(30, 88)
    await first.start(handle)
    await asyncio.wait_for(blocked.wait(), 1)
    await until(lambda: handled == ['30'])
    await first.stop()
    assert not api.acked and set(api.updates) == {10, 30}
    # Native cumulative offsets cannot selectively confirm30 across unfinished10.
    # A fresh process therefore recovers10 and may answer already-handled30 again.
    restarted, recovered = channel(api), []
    async def recover(event):
        recovered.append(event.text)
    await restarted.start(recover)
    try:
        await until(lambda: api.acked == [10, 30])
        assert recovered == ['10', '30']
    finally:
        await restarted.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['callback', 'membership'])
async def test_reconnect_requeues_popped_native_work_and_drains_more_than_one_window(kind):
    from ava_bot.tests.test_telegram import membership
    api, handled, changes = RetainingAPI(), [], []
    native = channel(api)
    failures = [1]
    baseline = api.call
    async def call(method, **params):
        if kind == 'callback' and method == 'answerCallbackQuery' and failures[0]:
            failures[0] -= 1
            raise ConnectionError('synthetic callback acknowledgement outage')
        return await baseline(method, **params)
    api.call = call
    async def changed(*change):
        if failures[0]:
            failures[0] -= 1
            raise ConnectionError('synthetic membership report outage')
        changes.append(change)
    native.on_group = changed
    if kind == 'callback':
        api.updates[1] = {'update_id': 1, 'callback_query': {
            'id': 'expired-fixture', 'data': 'missing-fixture-binding',
            'from': {'id': 77, 'is_bot': False},
            'message': {'message_id': 1, 'chat': {'id': 77, 'type': 'private'}}}}
    else:
        api.updates[1] = membership(1, 'left', 'member')
    for uid in range(2, 131):
        api.offer(uid, 1000 + uid)
    async def handle(event):
        handled.append(int(event.text))
    await native.start(handle)
    try:
        await until(lambda: len(api.acked) == 130)
        assert sorted(handled) == list(range(2, 131))
        assert len(handled) == len(set(handled))
        assert len(api.sent) == (1 if kind == 'callback' else 0)
        assert len(changes) == (1 if kind == 'membership' else 0)
        assert api.acked == list(range(1, 131))
    finally:
        await native.stop()


@pytest.mark.asyncio
async def test_idle_uses_long_poll_and_completion_during_active_poll_flushes_exact_frontier():
    api, native = RetainingAPI(), None
    active_poll, release_poll, handling, release_handler = (asyncio.Event() for _ in range(4))
    baseline = api.call
    async def call(method, **params):
        if method == 'getUpdates' and params['timeout'] == 1 and handling.is_set() and not release_poll.is_set():
            active_poll.set()
            await release_poll.wait()
        return await baseline(method, **params)
    api.call = call
    native = channel(api)
    async def handle(event):
        handling.set()
        await release_handler.wait()
    await native.start(handle)
    try:
        await until(lambda: any(params['timeout'] == 25 for params in api.requests))
        api.offer(10)
        await asyncio.wait_for(active_poll.wait(), 1)
        release_handler.set()
        await until(lambda: native._peer._updates[10][1])
        assert not api.acked  # In-progress native poll still owns the request lock.
        assert all(params.get('offset', 0) <= 10 for params in api.requests)
        release_poll.set()
        await until(lambda: api.acked == [10])
        assert any(params.get('offset') == 11 for params in api.requests)
        assert not native._peer._updates
    finally:
        release_handler.set()
        release_poll.set()
        await native.stop()


@pytest.mark.asyncio
async def test_duplicate_only_pending_polling_backs_off_until_work_completes():
    api, native, handling, release = RetainingAPI(), None, asyncio.Event(), asyncio.Event()
    native = channel(api)
    async def handle(event):
        handling.set()
        await release.wait()
    api.offer(10)
    await native.start(handle)
    try:
        await asyncio.wait_for(handling.wait(), 1)
        before = len(api.requests)
        await asyncio.sleep(.85)
        assert len(api.requests) - before <= 3
        assert not api.acked
        release.set()
        await until(lambda: api.acked == [10])
    finally:
        release.set()
        await native.stop()


@pytest.mark.asyncio
async def test_telegram_handler_abandon_skips_ack_keeps_workers_and_real_stop_cancels():
    from ava_bot.tests.test_ingress_recovery import channel_workers
    api, native = RetainingAPI(), None
    handled, blocked, cancelled = [], asyncio.Event(), asyncio.Event()
    native = channel(api)
    async def handle(event):
        if event.text == '10':
            raise asyncio.CancelledError  # Internal abandon, not Task.cancel().
        if event.text == '40':
            blocked.set()
            try:
                await asyncio.Event().wait()
            finally:
                if asyncio.current_task().cancelling():
                    cancelled.set()
        handled.append(event.text)
    await native.start(handle)
    try:
        await until(lambda: len(channel_workers(native)) == 4)
        workers = channel_workers(native)
        api.offer(10, 77)
        api.offer(30, 88)
        await until(lambda: handled == ['30'] and native._work.size == 0)
        assert channel_workers(native) == workers
        assert not api.acked and not native._peer._updates[10][1]
        assert all(params.get('offset', 0) <= 10 for params in api.requests)
        api.offer(40, 99)
        await asyncio.wait_for(blocked.wait(), 1)
        await asyncio.wait_for(native.stop(), 1)
        assert cancelled.is_set() and all(task.done() for task in workers)
        assert not api.acked and set(api.updates) == {10, 30, 40}
    finally:
        await native.stop()

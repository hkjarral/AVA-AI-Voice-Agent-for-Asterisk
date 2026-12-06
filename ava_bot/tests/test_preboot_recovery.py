# SPDX-License-Identifier: Elastic-2.0
"""Recovery policy through real native decoders and the Runtime/Core boundary.

All transports and Core responses are in-memory peers. Authorization refusal here
simulates the processing boundary; it does not validate live Core authorization.
"""
from contextlib import asynccontextmanager

import pytest

from ava_bot.channels.base import EXPIRED_CARD, Message
from ava_bot.channels.telegram import TelegramChannel
from ava_bot.runtime import NO_ACCESS, Runtime
from ava_bot.tests.evolution_contract import evolution_harness
from ava_bot.tests.test_multi_runtime import Core
from ava_bot.tests.test_slack import Harness, envelope
from ava_bot.tests.test_telegram import until
from ava_bot.tests.test_telegram_window import RetainingAPI

NOTICE = "I was restarting when you sent this and didn't act on it. Please send it again if you still need it."
CHANNELS = ('telegram', 'slack', 'whatsapp')


@asynccontextmanager
async def native_runtime(name, *, refusal=False, registered_at=100_000):
    clock = [registered_at]
    core = Core()
    config = dict(core.channels[name])
    if name == 'slack':
        config = {key: value for key, value in config.items()
                  if key not in {'team_id', 'app_id', 'bot_user_id'}}
    if name == 'whatsapp':
        config.update(mode='WHATSAPP-BAILEYS', instance='contract',
                      url='http://127.0.0.1', sending_number='15550001001')
    core.channels = {name: config}
    original = core.post

    async def post(path, payload):
        result = await original(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        if refusal and path == '/internal/chat/message' and payload.get('want_receipt'):
            return {'kind': 'text', 'text': NO_ACCESS}
        return result

    core.post = post
    peer = None

    def telegram(token, on_connected):
        nonlocal peer
        peer = RetainingAPI()
        return TelegramChannel(api=peer, clock=lambda: clock[0], on_connected=on_connected)

    def slack(**kwargs):
        nonlocal peer
        peer = Harness(on_verified=kwargs['on_verified'])
        peer.now = clock[0]
        return peer.channel

    def evolution(**kwargs):
        nonlocal peer
        channel, peer = evolution_harness(clock)
        channel._peer._on_verified = kwargs['on_verified']
        return channel

    runtime = Runtime(core, clock=lambda: clock[0], make_channel=telegram,
                      make_slack=slack, make_evolution=evolution)
    try:
        await runtime.refresh()
        await until(lambda: runtime.sessions[name].authority is not None)
        yield NativeCase(name, peer, core, clock, runtime)
    finally:
        await runtime.close()


class NativeCase:
    def __init__(self, name, peer, core, clock, runtime):
        self.name, self.peer, self.core, self.clock, self.runtime = name, peer, core, clock, runtime

    @property
    def business(self):
        return [payload for path, payload in self.core.posts
                if path == '/internal/chat/message' and payload.get('want_receipt')]

    @property
    def replies(self):
        if self.name == 'telegram':
            return [item['text'] for item in self.peer.sent]
        if self.name == 'slack':
            return [item['text'] for item in self.peer.api.writes]
        return [text for room, text in self.peer.sent]

    def offer(self, age, uid=1):
        stamp = None if age is None else self.clock[0] - age
        if self.name == 'telegram':
            self.peer.offer(uid)
            if stamp is None:
                del self.peer.updates[uid]['message']['date']
            else:
                self.peer.updates[uid]['message']['date'] = int(stamp)
        elif self.name == 'slack':
            raw = envelope('dm')
            raw['envelope_id'] = str(uid)
            raw['payload']['event_id'] = 'Ev' + str(uid)
            raw['payload']['event']['text'] = 'message ' + str(uid)
            if stamp is None:
                raw['payload'].pop('event_time')
                raw['payload']['event'].pop('ts')
            else:
                raw['payload']['event_time'] = int(stamp)
                raw['payload']['event']['ts'] = f'{stamp:.6f}'
            self.peer.api.frames.put_nowait(raw)
        else:
            self.peer.offer(str(uid), int(stamp) if stamp is not None else None, False,
                            Message('15550001002@s.whatsapp.net', '15550001002@s.whatsapp.net',
                                    None, 'message ' + str(uid), occurred_at=stamp))

    async def acknowledged(self, uid=1):
        if self.name == 'telegram':
            await until(lambda: uid in self.peer.acked)
        elif self.name == 'slack':
            await until(lambda: str(uid) in self.peer.api.acks)
        else:
            # Evolution has no application ACK; this proves receiver dequeue only.
            await until(lambda: str(uid) in self.peer.acks)
        # Fence receiver progress with a fresh ordinary event in the same room.
        self.offer(0, uid + 100)
        await until(lambda: any(p['text'] == (str(uid + 100) if self.name == 'telegram' else 'message ' + str(uid + 100)) for p in self.business)
                    and 'scoped reply' in self.replies)


@pytest.mark.asyncio
@pytest.mark.parametrize('name', CHANNELS)
@pytest.mark.parametrize('age', [60, 630])
async def test_recent_preboot_native_message_reaches_current_core(name, age):
    async with native_runtime(name) as case:
        case.offer(age)
        await until(lambda: len(case.business) == 1 and case.replies)
        assert case.replies == ['scoped reply']
        request = case.business[0]
        assert request['installation_binding'] == case.core.scope[name]
        health = [p for _, p in case.core.posts if p.get('op') == 'health']
        assert health[-1]['boot_id'] == case.runtime.sessions[name].boot_id


@pytest.mark.asyncio
@pytest.mark.parametrize('name', CHANNELS)
@pytest.mark.parametrize('age', [631, 660])
async def test_outside_recovery_window_gets_exact_notice_without_business_post(name, age):
    async with native_runtime(name) as case:
        case.offer(age)
        await until(lambda: case.replies)
        assert case.replies == [NOTICE]
        assert not case.business
        case.offer(age)  # Reissued native identity must not repeat the notice.
        await case.acknowledged()
        assert case.replies.count(NOTICE) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('name', CHANNELS)
@pytest.mark.parametrize('age', [86401, None])
async def test_ancient_or_missing_native_timestamp_keeps_existing_rejection(name, age):
    async with native_runtime(name) as case:
        case.offer(age)
        await case.acknowledged()
        assert len(case.business) == 1  # Only the fresh progress fence reached Core.
        assert NOTICE not in case.replies
        assert case.replies == ['scoped reply']


@pytest.mark.asyncio
@pytest.mark.parametrize('name', CHANNELS)
async def test_recovered_message_obeys_processing_time_core_refusal(name):
    async with native_runtime(name, refusal=True) as case:
        case.offer(60)
        await until(lambda: case.replies)
        assert len(case.business) == 1
        assert case.replies == [NO_ACCESS]


@pytest.mark.asyncio
async def test_preboot_telegram_callback_has_expired_wording_and_no_core_effect():
    async with native_runtime('telegram') as case:
        case.peer.offer(1)
        original = case.peer.updates[1].pop('message')
        original['date'] = case.clock[0] - 60
        case.peer.updates[1]['callback_query'] = {
            'id': 'fixture-query', 'from': original['from'],
            'message': original, 'data': 'old-process-binding',
        }
        await until(lambda: case.replies)
        assert case.replies == [EXPIRED_CARD]
        assert not case.business
        await case.acknowledged()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', CHANNELS)
async def test_subsecond_registration_cutoff_does_not_round_old_event_into_window(name):
    # Telegram's native date is integral; the registration clock need not be.
    async with native_runtime(name, registered_at=100_000.25) as case:
        case.offer(630.25)
        await until(lambda: case.replies)
        assert case.replies == [NOTICE]
        assert not case.business


@pytest.mark.asyncio
async def test_preboot_slack_callback_has_expired_wording_and_no_core_effect():
    async with native_runtime('slack') as case:
        raw = envelope('bound-button')
        raw['payload']['actions'][0]['action_ts'] = f'{case.clock[0] - 60:.6f}'
        raw['payload']['actions'][0]['action_id'] = 'apply'
        raw['payload']['channel']['id'] = 'D00000001'
        raw['payload']['container']['channel_id'] = 'D00000001'
        case.peer.api.frames.put_nowait(raw)
        await until(lambda: case.replies)
        assert case.replies == [EXPIRED_CARD]
        assert not case.business

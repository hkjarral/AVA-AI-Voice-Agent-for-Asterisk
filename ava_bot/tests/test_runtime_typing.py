# SPDX-License-Identifier: Elastic-2.0
"""Real native startup awaits must not permanently retire a typing keeper."""
import asyncio
import pytest
from ava_bot.channels.telegram import TelegramChannel
from ava_bot.channels.base import ChannelHealth
from ava_bot.runtime import Runtime, MESSAGE
from ava_bot.scheduler import DeliveryScheduler, PATH, LIVE_PATH, TYPING_EVERY
from ava_bot.tests.test_multi_runtime import Core
from ava_bot.tests.test_telegram import Api, message, until


class PollGate(Api):
    def __init__(self):
        super().__init__()
        self.poll_entered,self.poll_release=asyncio.Event(),asyncio.Event()
        self.actions=[]
    async def call(self,method,**params):
        if method=='getUpdates' and params['timeout']==0 and not self.poll_release.is_set():
            self.poll_entered.set()
            await self.poll_release.wait()
        if method=='sendChatAction':
            self.actions.append(params.copy())
            return True
        return await super().call(method,**params)


class ObservedScheduler(DeliveryScheduler):
    def __init__(self,core,clock):
        super().__init__(core,clock=clock)
        self.keepers=[]
        self.sleeping=asyncio.Queue()
        self.wake=asyncio.Queue()
    async def keep_typing(self,channel,current,**kwargs):
        self.keepers.append(asyncio.current_task())
        async def sleep(delay):
            self.sleeping.put_nowait(delay)
            await self.wake.get()
        await super().keep_typing(channel,current,sleep=sleep,**kwargs)


@pytest.mark.asyncio
async def test_postregistration_poll_yield_keeps_typing_owned_through_ready_terminal_and_reconnect():
    core,api,tick=Core(),PollGate(),[0.]
    core.channels={'telegram':core.channels['telegram']}
    baseline=core.post
    health_entered,health_release,admitted,answer_release=(asyncio.Event() for _ in range(4))
    working=[False]
    async def post(path,payload):
        if payload.get('op')=='handshake':
            return {**await baseline(path,payload),'features':['call_boot_id']}
        if payload.get('op')=='health' and not health_release.is_set():
            health_entered.set()
            await health_release.wait()
        if path==PATH:
            return {'items':[],'working':[{'channel':'telegram','chat_id':'77','since':100}] if working[0] else []}
        if path==LIVE_PATH:return {'items':[]}
        if path==MESSAGE and 'want_receipt' in payload:
            working[0]=True;admitted.set()
            await answer_release.wait()
            working[0]=False
        return await baseline(path,payload)
    core.post=post
    scheduler=ObservedScheduler(core,lambda:tick[0])
    runtime=Runtime(core,make_channel=lambda token,callback:TelegramChannel(
        api=api,clock=lambda:100,on_connected=callback,sleep=lambda _:asyncio.sleep(0)),
        scheduler=scheduler,clock=lambda:100,monotonic=lambda:tick[0])
    runtime.running=True
    refreshing=asyncio.create_task(runtime.refresh())
    try:
        await asyncio.wait_for(health_entered.wait(),1)
        assert not api.poll_entered.is_set() and not api.actions
        health_release.set()
        await refreshing
        await asyncio.wait_for(api.poll_entered.wait(),1)
        await until(lambda:scheduler.keepers)
        await asyncio.sleep(0)
        assert runtime.channel.health().state=='connecting'
        assert not scheduler.keepers[0].done()  # Parent regression: child exited here forever.
        assert not api.actions
        api.poll_release.set()
        await until(lambda:runtime.channel.health().state=='ready')
        api.incoming.put_nowait(message(1,100,text='slow turn'))
        await asyncio.wait_for(admitted.wait(),1)
        session=runtime.sessions['telegram']
        authority=session.authority
        await scheduler.poll(runtime.channel,authority,current=lambda:session.current(authority),licensed=lambda:True)
        assert api.actions==[{'chat_id':'77','action':'typing'}]
        # The owned keeper survives a temporary loss of native readiness, but
        # cannot send using the cached working room until readiness returns.
        while not scheduler.sleeping.empty():scheduler.sleeping.get_nowait()
        runtime.channel._health=ChannelHealth('connecting')
        tick[0]+=TYPING_EVERY
        scheduler.wake.put_nowait(None)
        await asyncio.wait_for(scheduler.sleeping.get(),1)
        assert len(api.actions)==1
        runtime.channel._health=ChannelHealth('ready')
        tick[0]+=TYPING_EVERY
        scheduler.wake.put_nowait(None)
        await until(lambda:len(api.actions)==2)
        answer_release.set()
        await until(lambda:api.replies)
        await runtime.channel.drain()
        tick[0]+=TYPING_EVERY
        scheduler.wake.put_nowait(None)
        await asyncio.sleep(0)
        assert len(api.actions)==2
        # Reconnect starts a new owned keeper while native readiness is pending.
        old=scheduler.keepers[0]
        scheduler.working.update("telegram",[{"channel":"telegram","chat_id":"9999"}])
        api.poll_entered.clear();api.poll_release.clear()
        api.incoming.put_nowait(ConnectionError('synthetic reconnect'))
        await asyncio.wait_for(api.poll_entered.wait(),1)
        await until(lambda:len(scheduler.keepers)==2)
        assert old.done() and not scheduler.keepers[1].done()
        assert not scheduler.busy('telegram')
        api.poll_release.set()
        await until(lambda:runtime.channel.health().state=='ready')
        await runtime.close()
        assert all(task.done() for task in scheduler.keepers)
        assert len(api.actions)==2
    finally:
        health_release.set();api.poll_release.set();answer_release.set()
        await asyncio.gather(refreshing,return_exceptions=True)
        await runtime.close()

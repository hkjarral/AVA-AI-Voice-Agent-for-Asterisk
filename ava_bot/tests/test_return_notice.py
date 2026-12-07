# SPDX-License-Identifier: Elastic-2.0
"""Return notice decorates a real currently authorized inbound reply only."""
import pytest

from ava_bot.channels.base import ButtonPress,Message
from ava_bot.tests.test_runtime import Channel,Core
from ava_bot.runtime import Runtime


@pytest.fixture
def returning(tmp_path):
    from ava_bot.lifecycle import Lifecycle
    notice=Lifecycle(tmp_path)
    notice.mark_returned('b'*32)
    return notice


@pytest.mark.asyncio
async def test_first_authorized_direct_reply_is_prefixed_then_plain_across_restart(returning):
    core=Core();core.enabled=True
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    await channel.handler(Message('77','77',None,'First ordinary question'))
    assert channel.sent[-1][1]=='AVA is back. Your links and settings were kept.\n\n3 calls today.'
    await runtime.close()
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    await channel.handler(Message('77','77',None,'Second ordinary question'))
    assert channel.sent[-1][1]=='3 calls today.'


@pytest.mark.parametrize('refusal',['no_receipt','current_denied','model_unavailable'])
@pytest.mark.asyncio
async def test_denied_or_unlinked_reply_does_not_consume_or_reveal_return_notice(returning,refusal):
    core=Core();core.enabled=True;post=core.post
    ticks=[0]
    async def rejected(path,body):
        if path.endswith('/message') and body.get('kind') is None and refusal=='no_receipt':
            return {'kind':'text','text':'This chat has no access. Link your account in AVA or ask your administrator.'}
        if path.endswith('/message') and body.get('kind') is None and refusal=='model_unavailable':
            return {'kind':'text','text':'The assistant model did not finish. Try your question again. Check the chosen model on the Providers page.'}
        if body.get('kind')=='check_delivery':return {'accepted':False}
        return await post(path,body)
    core.post=rejected
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,monotonic=lambda:ticks[0],lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    await channel.handler(Message('77','77',None,'An unauthorized question'))
    assert all('AVA is back' not in str(value) for _,value in channel.sent)
    core.post=post
    ticks[0]=6  # The ordinary five-second repeated-denial quiet period elapsed.
    await channel.handler(Message('77','77',None,'Now authorized'))
    assert channel.sent[-1][1].startswith('AVA is back.')


@pytest.mark.asyncio
async def test_tap_group_and_link_control_do_not_consume_return_notice(returning):
    core=Core();core.enabled=True
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    await channel.handler(ButtonPress('77','77','a'*32,1,'b'*64,action='confirm',reply_to='9'))
    await channel.handler(Message('77','-99','-99','Group question'))
    await channel.handler(Message('77','77',None,'/start avl_aaaaaaaaaaaaaaaaaaaaaa'))
    assert all('AVA is back' not in str(value) for _,value in channel.sent)
    await channel.handler(Message('77','77',None,'Ordinary direct question'))
    assert channel.sent[-1][1].startswith('AVA is back.')


@pytest.mark.asyncio
async def test_ambiguous_prefixed_reply_is_not_prefixed_again(returning):
    core=Core();core.enabled=True
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    send=channel.send_text
    async def ambiguous(room,text):
        await send(room,text)
        raise ConnectionError('ambiguous native fixture')
    channel.send_text=ambiguous
    with pytest.raises(ConnectionError):await channel.handler(Message('77','77',None,'First authorized'))
    channel.send_text=send
    await channel.handler(Message('77','77',None,'Retry question'))
    assert sum('AVA is back' in str(value) for _,value in channel.sent)==1


@pytest.mark.asyncio
async def test_delayed_reply_prefix_waits_for_real_fresh_lease_authorization(returning):
    from ava_bot.tests.test_scheduler import Core as DeliveryCore
    from ava_bot.channels.base import Capabilities
    core=Core();core.enabled=True;post=core.post
    delivery=[DeliveryCore()];valid=[False];current=[True]
    async def combined(path,body):
        if path.endswith('/deliveries'):
            result=await delivery[0].post(path,body)
            if body['op']=='attempt' and not valid[0]:current[0]=False
            return result
        if path.endswith('/message') and body.get('kind') is None:return {'kind':'none'}
        return await post(path,body)
    core.post=combined
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    channel.capabilities=Capabilities(True,True,True,True)
    await channel.handler(Message('77','77',None,'A delayed normal question'))
    assert not channel.sent
    await runtime.close()
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel
    channel.capabilities=Capabilities(True,True,True,True)
    delivery[0].attempt.update(destination='77',text='Authorized final reply',progress='replace')
    authority=runtime.sessions['telegram'].authority
    await runtime.scheduler.poll(channel,authority,current=lambda:current[0],licensed=lambda:True)
    assert not channel.sent
    valid[0]=True;current[0]=True;delivery[0]=DeliveryCore()
    delivery[0].attempt.update(destination='77',text='Authorized final reply',progress='replace')
    await runtime.scheduler.poll(channel,authority,current=lambda:current[0],licensed=lambda:True)
    assert channel.sent[-1][1]=='AVA is back. Your links and settings were kept.\n\nAuthorized final reply'
    assert delivery[0].state=='sent'


@pytest.mark.asyncio
async def test_business_return_is_an_authorized_inbound_reply_not_a_lifecycle_send(returning):
    from ava_bot.runtime import ChannelSession
    from ava_bot.channels.base import Capabilities
    core=Core();runtime=Runtime(core,clock=lambda:100,lifecycle=returning)
    runtime.first=100;runtime.clock_floor=100
    session=ChannelSession(runtime,'whatsapp','a'*32,0)
    channel=Channel('fixture',None);channel.name='whatsapp'
    channel.capabilities=Capabilities(False,True,False,False,True)
    session.channel=channel
    session.authority={'channel':'whatsapp','generation':0,'installation_binding':core.scope}
    runtime.sessions['whatsapp']=session
    await session._handle(channel,Message('12025550100@s.whatsapp.net','12025550100@s.whatsapp.net',None,'Normal inbound',occurred_at=100))
    assert channel.sent[-1][1].startswith('AVA is back.')
    assert any(body.get('kind')=='check_delivery' for _,body in core.calls)


@pytest.mark.asyncio
async def test_card_notice_failure_does_not_drop_the_authorized_card_or_delivery_ack(returning):
    from ava_bot.channels.base import Card
    core=Core();core.enabled=True;post=core.post
    async def card_reply(path,body):
        if path.endswith('/message') and body.get('kind') is None:
            return {'kind':'card','receipt':'a'*32,'card':{'kind':'action_review','fields':[['Change','Synthetic review']],
                'buttons':[{'label':'Confirm','action':'confirm','item_id':'b'*32,'version':1,'hash':'c'*64}]}}
        return await post(path,body)
    core.post=card_reply
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100,lifecycle=returning)
    await runtime.refresh();channel=runtime.channel;send=channel.send_text
    async def ambiguous_notice(room,text):
        await send(room,text);raise ConnectionError('ambiguous notice fixture')
    channel.send_text=ambiguous_notice
    await channel.handler(Message('77','77',None,'Authorized review request'))
    assert isinstance(channel.sent[-1][1],Card)
    assert any(body.get('kind')=='delivered' for _,body in core.calls)
    assert sum('AVA is back' in str(value) for _,value in channel.sent)==1


@pytest.mark.asyncio
async def test_long_delayed_result_keeps_its_lease_outcome_when_notice_only_send_fails(returning):
    from ava_bot.tests.test_scheduler import Core as DeliveryCore,Channel as DeliveryChannel,AUTH
    from ava_bot.scheduler import DeliveryScheduler
    core=DeliveryCore();channel=DeliveryChannel();scheduler=DeliveryScheduler(core)
    returning.defer_return('telegram','77',AUTH['installation_binding'],AUTH['generation'])
    core.attempt.update(destination='77',text='x'*4096,progress='replace')
    scheduler.return_prefix=lambda ch,item,scope:returning.return_prefix(ch.name,item['destination'],scope['installation_binding'],scope['generation'],deferred=True)
    send=channel.send_text
    async def notice_error(room,text):
        if text.startswith('AVA is back'):raise ConnectionError('notice-only fixture')
        return await send(room,text)
    channel.send_text=notice_error
    await scheduler.poll(channel,AUTH,current=lambda:True,licensed=lambda:True)
    assert core.state=='sent'
    assert ('text','77','x'*4096) in channel.calls

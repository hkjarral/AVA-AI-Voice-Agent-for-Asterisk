# SPDX-License-Identifier: Elastic-2.0
"""Private local removal handshake uses durable dispatch-before-send deduplication."""
from types import SimpleNamespace
import json

import pytest

from ava_bot.channels.base import Capabilities,SentRef


class Channel:
    name='telegram'
    capabilities=Capabilities(True,True,True,True)
    def __init__(self):self.sent=[];self.edited=[]
    async def send_text(self, room, text):self.sent.append((room,text));return SentRef(room,'1')
    async def edit(self, ref, text):self.edited.append((ref,text));return ref


@pytest.mark.asyncio
async def test_removal_edits_pending_direct_cards_once_and_acks_matching_operation(tmp_path):
    from ava_bot.lifecycle import Lifecycle, write
    channel=Channel();ref=SentRef('123','1')
    runtime=SimpleNamespace(sessions={'telegram':SimpleNamespace(channel=channel,held_cards={ref:100})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'keep','at':1})
    await Lifecycle(tmp_path).poll(runtime)
    await Lifecycle(tmp_path).poll(runtime)
    assert len(channel.sent)==1 and len(channel.edited)==1
    assert 'expired' in channel.edited[0][1]
    assert json.loads((tmp_path/'removal.ack.json').read_text())=={'operation_id':'b'*32,'chats_notified':1}




@pytest.mark.asyncio
async def test_ambiguous_native_notice_attempt_is_never_replayed_after_restart(tmp_path):
    from ava_bot.lifecycle import Lifecycle, write
    channel=Channel()
    async def ambiguous(room,text):
        channel.sent.append((room,text));raise ConnectionError('ambiguous fixture')
    channel.send_text=ambiguous
    runtime=SimpleNamespace(sessions={'telegram':SimpleNamespace(channel=channel,held_cards={SentRef('123','1'):100})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'keep','at':1})
    await Lifecycle(tmp_path).poll(runtime)
    runtime.sessions['telegram'].held_cards={SentRef('123','1'):100}
    await Lifecycle(tmp_path).poll(runtime)
    assert len(channel.sent)==1
    assert json.loads((tmp_path/'removal.ack.json').read_text())['chats_notified']==0


@pytest.mark.asyncio
async def test_corrupted_dispatch_ledger_fails_closed_instead_of_sending_again(tmp_path):
    from ava_bot.lifecycle import Lifecycle,write
    channel=Channel()
    runtime=SimpleNamespace(sessions={'telegram':SimpleNamespace(channel=channel,held_cards={SentRef('123','1'):100})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'keep','at':1})
    write(tmp_path/'lifecycle.json',{'remove:'+'b'*32:'corrupted fixture'})
    with pytest.raises(ValueError,match='ledger invalid'):await Lifecycle(tmp_path).poll(runtime)
    assert not channel.sent


@pytest.mark.asyncio
async def test_removal_never_notifies_a_group_or_changes_an_unrelated_card(tmp_path):
    from ava_bot.lifecycle import Lifecycle,write
    channel=Channel()
    runtime=SimpleNamespace(sessions={'telegram':SimpleNamespace(channel=channel,held_cards={SentRef('-123','1'):100})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'erase','at':1})
    await Lifecycle(tmp_path).poll(runtime)
    assert channel.sent==[] and channel.edited==[]




@pytest.mark.asyncio
async def test_removal_covers_real_adapter_peer_buttons_and_numbered_choices(tmp_path):
    from ava_bot.lifecycle import Lifecycle,write
    channel=Channel();ref=SentRef('123','9')
    channel._peer=SimpleNamespace(clock=lambda:1,buttons={'opaque':(100,ref,None)},choices={})
    runtime=SimpleNamespace(sessions={'telegram':SimpleNamespace(channel=channel,held_cards={})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'keep','at':1})
    await Lifecycle(tmp_path).poll(runtime)
    assert len(channel.sent)==1 and channel.edited[0][0]==ref
    assert channel._peer.buttons=={}


@pytest.mark.parametrize('destination',['12025550100@s.whatsapp.net','12025550100@lid'])
@pytest.mark.asyncio
async def test_numbered_whatsapp_pending_cards_are_notified_without_group_delivery(tmp_path,destination):
    from ava_bot.lifecycle import Lifecycle,write
    channel=Channel();channel.name='whatsapp'
    ref=SentRef(destination,'9')
    channel._peer=SimpleNamespace(clock=lambda:1,buttons={},choices={destination:(100,ref,(),False)})
    runtime=SimpleNamespace(sessions={'whatsapp':SimpleNamespace(channel=channel,held_cards={})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'keep','at':1})
    await Lifecycle(tmp_path).poll(runtime)
    assert len(channel.sent)==1 and channel.sent[0][0]==destination
    assert channel._peer.choices=={}




@pytest.mark.asyncio
async def test_claim_required_removal_skips_and_logs_once_without_a_native_send(tmp_path,caplog):
    from ava_bot.lifecycle import Lifecycle,write
    channel=Channel();channel.name='whatsapp'
    channel.capabilities=Capabilities(False,True,False,False,True)
    destination='12025550100@s.whatsapp.net'
    runtime=SimpleNamespace(sessions={'whatsapp':SimpleNamespace(channel=channel,held_cards={SentRef(destination,'9'):100})},
        monotonic=lambda:1,removing=False,healthy=True,clock_install='a'*32)
    write(tmp_path/'removal.json',{'operation_id':'b'*32,'mode':'keep','at':1})
    with caplog.at_level('INFO'):
        await Lifecycle(tmp_path).poll(runtime)
        await Lifecycle(tmp_path).poll(runtime)
    assert not channel.sent and not channel.edited
    assert len([r for r in caplog.records if 'proactive_claim_required' in r.message])==1
    assert destination not in caplog.text

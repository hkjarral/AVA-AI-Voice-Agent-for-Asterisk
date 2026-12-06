# SPDX-License-Identifier: Elastic-2.0
"""Call controls carry the original native proof; bare approval never places a call."""
import pytest
from ava_bot.channels.base import ButtonPress,Message,Card
from ava_bot.runtime import Runtime,MESSAGE,DECIDE
from ava_bot.tests.test_runtime import Core,Channel

ID="a"*32
HASH="b"*64


@pytest.mark.asyncio
async def test_call_native_card_buttons_and_quoted_controls_keep_exact_proof():
    core=Core();core.enabled=True
    baseline=core.post
    decisions=[]
    async def post(path,payload):
        if path==DECIDE:
            decisions.append(payload)
            return {"kind":"text","text":"Fixture control accepted.","receipt":"z"*32}
        result=await baseline(path,payload)
        if path==MESSAGE and payload.get("text")=="show":
            return {"kind":"card","receipt":"x"*32,"card":{"kind":"action_review","fields":[["Message","Fixture"]],
                "buttons":[{"label":label,"action":action,"item_id":ID,"version":1,"hash":HASH}
                           for label,action in (("Approve and call","confirm"),("Edit wording","call_edit"),("Cancel","call_cancel"))]}}
        return result
    core.post=post
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100)
    await runtime.refresh()
    try:
        channel=runtime.channel
        await channel.handler(Message("11","11",None,"show"))
        assert isinstance(channel.sent[-1][1],Card)
        await channel.handler(ButtonPress("11","11",ID,1,HASH,action="call_edit",reply_to="1"))
        assert decisions[-1]["action"]=="call_edit" and decisions[-1]["proof"]=={"action":"confirm","id":ID,"version":1,"hash":HASH}
        await channel.handler(Message("11","11",None,"refresh",reply_to="1"))
        assert decisions[-1]["action"]=="call_refresh" and decisions[-1]["native"]=="1"
        await channel.handler(Message("11","11",None,"approve and call",reply_to="1"))
        assert decisions[-1]["action"]=="confirm" and decisions[-1]["native"]=="1"
        count=len(decisions)
        await channel.handler(Message("11","11",None,"approve and call"))
        assert len(decisions)==count
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised",[False,True])
async def test_boot_id_is_sent_only_after_core_feature_negotiation(advertised):
    core=Core();core.enabled=True
    baseline=core.post
    async def post(path,payload):
        result=await baseline(path,payload)
        if payload.get("op")=="handshake" and advertised:
            result["features"]=["call_boot_id"]
        if payload.get("op")=="health" and not advertised:
            assert "boot_id" not in payload,"legacy Admin Health forbids new fields"
        return result
    core.post=post
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100)
    await runtime.refresh()
    try:
        await runtime.sessions["telegram"].health()
        health=[body for _,body in core.calls if body.get("op")=="health"]
        assert health and all(("boot_id" in body)==advertised for body in health)
        if advertised:
            assert health[-1]["boot_id"]==runtime.sessions["telegram"].boot_id
    finally:
        await runtime.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", [False, True])
async def test_operator_button_list_only_after_core_negotiation(advertised):
    core = Core()
    core.enabled = True
    baseline = core.post

    async def post(path, payload):
        if path == MESSAGE and not advertised:
            assert "operator_buttons" not in payload
        result = await baseline(path, payload)
        if payload.get("op") == "handshake" and advertised:
            result["features"] = ["operator_alert_buttons_v1"]
        return result

    core.post = post
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        await runtime.channel.handler(Message("11", "11", None, "hello"))
        requests = [
            payload
            for path, payload in core.calls
            if path == MESSAGE and "text" in payload
        ]
        assert requests and all(
            ("operator_buttons" in p) == advertised for p in requests
        )
        if advertised:
            assert requests[-1]["operator_buttons"] == [
                "alert_restart",
                "alert_switch",
                "call_alert_details",
                "wait_details",
            ]
    finally:
        await runtime.close()


def test_typed_call_edit_chooser_has_exact_core_proofs():
    from ava_bot.runtime import _card
    actions=('call_edit_number','call_edit_greeting','call_edit_message','call_edit_prompt','call_edit_keep')
    obj={'kind':'call_edit_fields','fields':[['Edit','Choose a field']],
         'buttons':[{'label':action,'action':action,'item_id':ID,'version':2,'hash':HASH} for action in actions]}
    assert tuple(b.action for b in _card(obj).buttons)==actions
    obj['buttons'][0]['version']=1
    with pytest.raises(ValueError,match='invalid_call_edit_fields'):
        _card(obj)


def test_details_is_a_bound_fourth_call_card_control():
    from ava_bot.runtime import _card
    obj={'kind':'action_review','fields':[['Number','+002765'],['Greeting','Hello'],['Message','Ready']],
         'buttons':[{'label':action,'action':action,'item_id':ID,'version':1,'hash':HASH}
                    for action in ('confirm','call_edit','cancel','call_details')]}
    assert len(_card(obj).buttons)==4


@pytest.mark.asyncio
@pytest.mark.parametrize('word',['edit','cancel','extra instruction','keep current wording'])
async def test_bare_edit_or_cancel_reaches_conversation_without_guessing_a_card(word):
    core=Core();core.enabled=True
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100)
    await runtime.refresh()
    try:
        before=len(core.calls)
        await runtime.channel.handler(Message('11','11',None,word))
        calls=core.calls[before:]
        assert any(path==MESSAGE and body.get('text')==word for path,body in calls)
        assert not any(path==DECIDE for path,_ in calls)
    finally:
        await runtime.close()


def test_pending_field_prompt_accepts_only_keep_current_wording_control():
    from ava_bot.runtime import _card
    obj={'kind':'call_edit_fields','fields':[['Edit','Change greeting or keep current wording']],
         'buttons':[{'label':'Keep current wording','action':'call_edit_keep','item_id':ID,'version':1,'hash':HASH}]}
    assert _card(obj).buttons[0].action=='call_edit_keep'
    obj['buttons'][0]['action']='confirm'
    with pytest.raises(ValueError,match='invalid_call_edit_fields'):
        _card(obj)


@pytest.mark.asyncio
@pytest.mark.parametrize('actions',[
    ('call_edit_number','call_edit_greeting','call_edit_message','call_edit_prompt','call_edit_keep'),
    ('call_edit_keep',),
])
async def test_call_edit_delivery_binds_native_message_for_chooser_and_keep_prompt(actions):
    core=Core();core.enabled=True
    baseline=core.post
    async def post(path,body):
        result=await baseline(path,body)
        if path==MESSAGE and body.get('text')=='show edit':
            return {'kind':'card','receipt':'e'*32,'card':{'kind':'call_edit_fields','fields':[['Edit','Choose or keep current wording']],
                'buttons':[{'label':action,'action':action,'item_id':ID,'version':1,'hash':HASH} for action in actions]}}
        return result
    core.post=post
    runtime=Runtime(core,make_channel=Channel,clock=lambda:100)
    await runtime.refresh()
    try:
        await runtime.channel.handler(Message('11','11',None,'show edit'))
        delivered=[body for path,body in core.calls if path==MESSAGE and body.get('kind')=='delivered' and body.get('receipt')=='e'*32]
        assert len(delivered)==1
        assert delivered[0].get('native_ref')=='1'
        # Keep/edit prompts are context, never an implicit whole-call approval.
        assert not runtime.sessions['telegram'].next_cards
    finally:
        await runtime.close()

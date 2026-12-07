"""Exact capability echo regressions through real signed Core and final publication."""
import json
from pathlib import Path
import sys

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_agent_behaviour_joined import baseline_site,joined,flow,people,signed,ready,call


def group_actor(site,audience='counts'):
    from services import chat_authority,chat_links
    direct=site[1];group='-73002'
    chat_links.allow_group('telegram',group,owner=direct.on_behalf_of.id,audience=audience)
    return chat_authority.resolve('telegram',direct.external_id,group,generation=direct.generation,
                                 installation_binding=direct.installation_binding)


def send(site,actor,text):
    from chat.test_apply import acknowledge
    identity={'channel':actor.channel,'generation':actor.generation,'installation_binding':actor.installation_binding,
              'external_id':actor.external_id,'conversation_id':actor.group_id,'is_group':True,'group_id':actor.group_id}
    payload={**identity,'text':text,'want_receipt':True};before=len(site[7])
    response=site[2]('/internal/chat/message',payload).json()
    if len(site[7])==before and 'stored' in response.get('text',''):
        acknowledge(site[2],identity,response)
        response=site[2]('/internal/chat/message',payload).json()
    return response


def permission_answer(site,actor,build):
    from services.agent_response_words import self_description
    canonical=self_description(actor)
    def finish(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert result['text']==canonical  # Actual Core tool result, not a fake receipt.
        return {'content':build(canonical)}
    site[6].extend([call('self_description',{}),finish])
    response=send(site,actor,'What can you do in this group?')
    assert response['kind']=='text',response
    return response['text'],canonical


def events(site):
    return [(r[0],json.loads(r[1])) for r in site[8]._db.execute('SELECT kind,payload_json FROM events ORDER BY id')]


@pytest.mark.parametrize('copies',(1,2,3))
def test_exact_current_core_permission_echo_is_delivered_once(baseline_site,copies):
    site=baseline_site;actor=group_actor(site)
    text,canonical=permission_answer(site,actor,lambda c:'Here is the scope.\n\n'+'\n\n'.join([c]*copies))
    observed=events(site)
    assert sum(k=='user' for k,p in observed)==1
    assert sum(k=='tool_result' and p.get('name')=='self_description' for k,p in observed)==1
    finals=[p for k,p in observed if k=='assistant' and not p.get('tool_call_ids')]
    assert len(finals)==1 and finals[0]['content'].count(canonical)==copies
    assert text.count(canonical)==1
    assert text.endswith(canonical) and 'Here is the scope.' in text


def test_partial_permission_wording_in_model_prose_is_preserved(baseline_site):
    site=baseline_site;actor=group_actor(site)
    partial='I can read aggregate call statistics and active-call counts.'
    prefix='For this explanation: '+partial+' Keep this context sentence.'
    text,canonical=permission_answer(site,actor,lambda c:prefix)
    assert text==prefix+'\n\n'+canonical
    assert text.count(canonical)==1


@pytest.mark.parametrize('echo',(False,True))
def test_final_4000_character_budget_preserves_one_complete_core_block(baseline_site,echo):
    site=baseline_site;actor=group_actor(site)
    text,canonical=permission_answer(site,actor,lambda c:(c+'\n\n' if echo else '')+'Context '*700)
    assert len(text)<=4000 and text.endswith(canonical)
    assert text.count(canonical)==1


def test_audience_downgrade_uses_only_fresh_current_turn_core_permissions(baseline_site):
    from services import chat_authority,chat_links
    site=baseline_site;old=group_actor(site,'call_content')
    old_text,old_canonical=permission_answer(site,old,lambda c:'First group scope.')
    assert old_text.endswith(old_canonical) and old.has('calls.content')
    chat_links.change_group('telegram',old.group_id,audience='counts')
    actor=chat_authority.resolve('telegram',old.external_id,old.group_id,generation=old.generation,
                                 installation_binding=old.installation_binding)
    assert actor.audience=='counts' and not actor.has('calls.content')
    text,canonical=permission_answer(site,actor,lambda c:'Current group scope.')
    assert canonical!=old_canonical and old_canonical not in text
    assert text=='Current group scope.\n\n'+canonical


def test_model_permission_text_without_trusted_tool_receipt_is_not_a_render_trigger(baseline_site):
    from services.agent_response_words import self_description
    site=baseline_site;actor=group_actor(site)
    canonical=self_description(actor)
    prose='Quoted policy text: '+canonical+' End quote.'
    site[6].append({'content':prose})
    response=send(site,actor,'Quote this group policy without running any tool.')
    assert response['text']==prose
    assert not [p for k,p in events(site) if k=='tool_result' and p.get('capability_text')]

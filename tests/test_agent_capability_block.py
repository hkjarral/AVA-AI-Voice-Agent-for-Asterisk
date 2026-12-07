"""Real Core binding and display cap protect the per-turn capability block."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_behaviour_joined import baseline_site, joined, flow, people, signed, ready, call  # noqa: F401
from test_request_safety_journey import _message


def group_message(signed, actor, text):
    from chat.test_apply import acknowledge
    identity = {'channel': actor.channel, 'generation': actor.generation,
                'installation_binding': actor.installation_binding, 'external_id': actor.external_id,
                'conversation_id': actor.group_id, 'is_group': True, 'group_id': actor.group_id}
    body = {**identity, 'text': text, 'want_receipt': True}
    response = signed('/internal/chat/message', body).json()
    if 'stored' in response.get('text', ''):
        acknowledge(signed, identity, response)
        response = signed('/internal/chat/message', body).json()
    return response


def test_core_display_cap_preserves_whole_canonical_block(baseline_site):
    from services.agent_response_words import self_description
    _, actor, signed, _, _, _, scripted, _, _ = baseline_site
    canonical = self_description(actor)
    scripted.extend([call('self_description', {'declared_intent': 'read'}), {'content': 'x' * 32000}])
    response = _message(signed, actor, 'Explain my permissions and answer my question')
    assert len(response['text']) == 4000
    assert response['text'].endswith('\n\n' + canonical) and response['text'].count(canonical) == 1


@pytest.mark.parametrize('change', ['grants', 'audience'])
def test_midturn_downgrade_keeps_link_and_read_access_but_refuses_stale_words(baseline_site, monkeypatch, change):
    from services import agent_routing, agent_store, chat_authority, chat_links
    store, actor, signed, _, restarts, _, scripted, _, local = baseline_site
    monkeypatch.setattr(agent_routing, 'SYNC_WINDOW', .01)
    if change == 'audience':
        group_id = '-73002'
        chat_links.allow_group(actor.channel, group_id, owner=actor.on_behalf_of.id, audience='call_content')
        actor = chat_authority.resolve(actor.channel, actor.external_id, group_id,
            generation=actor.generation, installation_binding=actor.installation_binding)
    assert actor.has('calls.content')
    if change == 'grants':
        assert actor.has('config.approve')
    downgraded = []
    def finish_after_downgrade(wire):
        assert 'read permitted call content' in json.loads(wire['messages'][-1]['content'])['text']
        if change == 'grants':
            store.update(actor.on_behalf_of.id, role='viewer', extra_capabilities=[])
        else:
            chat_links.change_group(actor.channel, actor.group_id, audience='counts')
        fresh = chat_authority.resolve(actor.channel, actor.external_id, actor.group_id,
            generation=actor.generation, installation_binding=actor.installation_binding)
        assert fresh is not None and fresh.link_id == actor.link_id and fresh.has('calls.read')
        assert not fresh.has('calls.content') and not fresh.has('config.approve')
        downgraded.append(fresh)
        return {'content': 'Old turn answer.'}
    scripted.extend([call('self_description', {'declared_intent': 'read'}), finish_after_downgrade])
    send = group_message if actor.group_id else _message
    response = send(signed, actor, 'Describe my permissions and identity')
    assert len(downgraded) == 1
    assert 'read permitted call content' not in response.get('text', '')
    assert any(json.loads(row[0]).get('code') == 'stale_turn' and json.loads(row[0]).get('at') == 'reply'
               for row in local._db.execute("SELECT payload_json FROM events WHERE kind='error'"))
    assert json.loads(local._db.execute('SELECT outbox_json FROM turn_state').fetchone()[0])['pending'] == []
    assert agent_store.read('SELECT count(*) FROM agent_replies')[0][0] == 0
    assert not restarts and not scripted
    # The still-linked sender's new turn receives neither old grants nor the old block.
    scripted.append({'content': 'New read answer.'})
    response = send(signed, downgraded[0], 'How many calls are there now?')
    assert response['text'] == 'New read answer.'

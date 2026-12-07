"""Ordinary requests reach the harness; explicit commands keep their fixed path."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_request_safety_journey import joined, flow, people, signed, ready, _message  # noqa: F401


@pytest.mark.parametrize('text', [
    'Call history is confusing; tell me why the latest call happened',
    'Remember last two calls and summarize their topics',
    'Call details are confusing; explain the latest call',
    'Send me a daily summary at 18:00 every day',
])
def test_ordinary_requests_reach_harness_without_parser_writes(joined, text):
    from services import agent_store, chat_authority, chat_memory, chat_subscriptions
    store, person, signed, model, restarts, _, scripted, wires, _ = joined
    store.update(person.on_behalf_of.id, extra_capabilities=['outbound.call'])
    person = chat_authority.resolve(person.channel, person.external_id, generation=person.generation,
                                    installation_binding=person.installation_binding)
    model.classifier_responses.append('{"intent":"read"}')
    scripted.append({'content': 'I received the complete request.'})
    response = _message(signed, person, text)
    assert response['text'] == 'I received the complete request.'
    import json
    from services.agent_request_safety import CLASSIFIER_PROMPT
    assert len(wires) == 2 and model.turns[-1]['text'] == text and not scripted
    assert wires[0]['messages'][0]['content'] == CLASSIFIER_PROMPT and wires[0]['tools'] == []
    projection = json.loads(wires[0]['messages'][1]['content'])
    assert projection['operator_request'] == text and projection['offer'] is None
    assert set(projection) == {'operator_request', 'allowed_action_classes', 'offer'}
    assert wires[1]['messages'][-1] == {'role': 'user', 'content': text}
    assert not model.classifier_responses
    assert chat_memory.list_notes(person) == []
    assert chat_subscriptions.mine(person.on_behalf_of.id) == []
    assert not restarts and not agent_store.read('SELECT 1 FROM chat_action_intents')


def test_explicit_note_commands_still_work_without_model(joined):
    from services import chat_memory
    _, person, signed, model, _, _, scripted, wires, _ = joined
    response = _message(signed, person, '/remember The synthetic desk opens at nine')
    assert 'Saved note' in response['text']
    notes = chat_memory.list_notes(person)
    assert len(notes) == 1 and notes[0]['text'] == 'The synthetic desk opens at nine'
    assert 'synthetic desk' in _message(signed, person, 'list notes')['text']
    assert 'forgot note' in _message(signed, person, '/forget note ' + str(notes[0]['id']))['text']
    assert chat_memory.list_notes(person) == [] and not wires and not model.turns and not scripted


def test_disabled_harness_keeps_legacy_explicit_note_grammar(joined, monkeypatch):
    from services import agent_routing, chat_memory
    _, person, signed, model, _, _, _, wires, _ = joined
    monkeypatch.setattr(agent_routing, 'available', lambda actor=None: False)
    response = _message(signed, person, 'Remember that the synthetic desk opens at nine')
    assert 'Saved note' in response['text']
    assert len(chat_memory.list_notes(person)) == 1 and not model.turns and not wires


@pytest.mark.parametrize('text, expected', [('/privacy', 'keep'), ('/reports', 'subscriptions'),
                                           ('Digest only', 'feed'), ('feed', 'feed')])
def test_fixed_commands_and_menu_choices_bypass_model(joined, text, expected):
    _, person, signed, model, _, _, _, wires, _ = joined
    response = _message(signed, person, text)
    assert expected in str(response).lower()
    assert not model.turns and not wires


def test_explicit_report_schedule_still_writes_only_when_commanded(joined):
    from services import chat_subscriptions
    _, person, signed, model, _, _, _, wires, _ = joined
    response = _message(signed, person, '/reports schedule 18:00 weekdays')
    assert 'Report scheduled' in response['text']
    assert len(chat_subscriptions.mine(person.on_behalf_of.id)) == 1
    assert not model.turns and not wires


@pytest.mark.parametrize('text, expected', [
    ('call open ' + 'a' * 32, True), ('call details ' + 'b' * 32, True),
    ('Call details are confusing; explain the latest call', False),
    ('waitdetails ' + 'c' * 32, True), ('waitdetails are confusing', False),
    ('pbxdetails ' + 'd' * 32, True), ('alertreview restart ' + 'e' * 32, True),
    ('pick cc_' + 'f' * 24, True), ('send pages again', True),
    ('Remember last two calls and summarize their topics', False),
])
def test_fixed_command_gate_uses_only_command_syntax(text, expected):
    from api import chat_gateway
    from services import chat_conversation
    assert chat_gateway._fixed_message(text, chat_conversation.memory_command(text)) is expected


@pytest.mark.parametrize('text, field, expected', [
    ('feed quiet hours 22:00-06:00', 'quiet_start', '22:00'),
    ('feed digest at 18:30', 'digest_at', '18:30'),
])
def test_documented_bare_feed_parameters_keep_their_command_path(joined, text, field, expected):
    from services import chat_call_feed
    _, person, signed, model, _, _, _, wires, _ = joined
    _message(signed, person, 'Digest only')
    response = _message(signed, person, text)
    assert 'feed' in str(response).lower()
    assert getattr(chat_call_feed.settings(person), field) == expected
    assert not model.turns and not wires


def test_active_edit_reply_stays_with_its_existing_handler(joined, monkeypatch):
    from services import chat_call_flow
    _, person, signed, model, _, _, _, wires, _ = joined
    seen = []
    def pending_edit(actor, room, text, reply_to):
        seen.append((actor.external_id, room, text))
        return {'kind': 'text', 'text': 'Existing draft edit handled.'}, None
    monkeypatch.setattr(chat_call_flow, 'accept_edit', pending_edit)
    response = _message(signed, person, 'The new literal synthetic wording')
    assert response['text'] == 'Existing draft edit handled.' and len(seen) == 1
    assert not model.turns and not wires


@pytest.mark.parametrize('delivery', ['sync', 'pending'])
@pytest.mark.parametrize('text', ['call 2765 and say SYNTHETIC_CALL_CONTENT_CANARY', 'How many calls today?', '/ask synthetic call counts'])
def test_harness_prose_keeps_activity_metadata_only(joined, monkeypatch, delivery, text):
    from services import chat_authority, agent_routing
    store, person, signed, model, _, _, scripted, _, _ = joined
    if delivery == 'pending':
        model.hold_harness = True
        monkeypatch.setattr(agent_routing, 'SYNC_WINDOW', .01)
    store.update(person.on_behalf_of.id, extra_capabilities=['outbound.call'])
    person = chat_authority.resolve(person.channel, person.external_id, generation=person.generation,
                                    installation_binding=person.installation_binding)
    with store.transaction() as db:
        db.execute('INSERT OR REPLACE INTO assistant_activity_settings VALUES(1,1)')
    scripted.append({'content': 'I received the request.'})
    _message(signed, person, text)
    with store.transaction() as db:
        rows = db.execute("SELECT message_text,result,at,channel,account_id FROM assistant_actions WHERE kind='message'").fetchall()
    assert rows and all(row['message_text'] is None for row in rows)
    assert all(row['result'] == 'completed' and row['at'] and row['channel'] == person.channel
               and row['account_id'] == person.on_behalf_of.id for row in rows)



def test_disabled_harness_preserves_opted_in_fallback_activity_capture(joined, monkeypatch):
    from api import chat_gateway
    from assistant.runtime import Answer
    from services import agent_routing
    store, person, signed, model, _, _, _, wires, _ = joined
    monkeypatch.setattr(agent_routing, 'available', lambda actor=None: False)
    async def fallback(*args, **kwargs):
        return Answer(text='There were 2 calls.', model={'provider': 'fixture', 'model': 'synthetic'})
    monkeypatch.setattr(chat_gateway, 'ask', fallback)
    with store.transaction() as db:
        db.execute('INSERT OR REPLACE INTO assistant_activity_settings VALUES(1,1)')
    text = 'How many calls today?'
    response = _message(signed, person, text)
    assert response['text'] == 'There were 2 calls.'
    with store.transaction() as db:
        rows = db.execute("SELECT message_text FROM assistant_actions WHERE kind='message'").fetchall()
    assert any(row['message_text'] == text for row in rows)
    assert not model.turns and not wires

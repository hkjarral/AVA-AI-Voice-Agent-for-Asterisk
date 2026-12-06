"""Card lifecycle helpers run inside the real Admin image. Synthetic data only.

Invoked as ``python /fixture/k2_scenario.py <name> [args...]``; every helper prints
one JSON line. Cards are kept under /app/project/k2-<label>.json for later taps.
"""
import json
from pathlib import Path
import re
import sys
import time

import scenario as S
from services.accounts import AccountStore

STATE = Path('/app/project')


def _out(value):
    print(json.dumps(value, default=str))


def _save(label, value):
    (STATE / ('k2-' + label + '.json')).write_text(json.dumps(value))


def _load(label):
    return json.loads((STATE / ('k2-' + label + '.json')).read_text())


def _enable(name):
    from services import chat_action_settings
    from services.principal import Principal
    operator = S.link()
    account = AccountStore().get(operator)
    actor = Principal('user', account.id, account.username, account.capabilities, True)
    row = next(r for r in chat_action_settings.read()['actions'] if r['name'] == name)
    chat_action_settings.configure_action(name, True, expected=row['version'], actor=actor)


def enable(name):
    _enable(name)
    _out({'case': 'enabled', 'name': name})


def link(room):
    room = int(room)
    S.link() if room == 10001 else S.link_room(room)
    _out({'case': 'link', 'room': room})


def proposal(room, slug, greeting):
    """A real pending agent_update proposal, reviewable in the room's linked chat (Admin's browser grant)."""
    from assistant.proposal_apply import prepare
    from assistant import proposals
    from services import chat_approval, chat_links
    from services.principal import Principal
    room = int(room)
    S.link() if room == 10001 else S.link_room(room)
    resolved = chat_links.resolve_account('telegram', str(room))
    account = AccountStore().get(resolved)
    actor = Principal('user', account.id, account.username, account.capabilities, True)
    changes = prepare('agent_update', 'agent:' + slug, {'greeting': greeting}, validate_only=True)
    row = proposals.create('agent_update', 'agent:' + slug, changes, {'greeting': 'Synthetic qualification reason.'},
                           'Update Agent ' + slug, requested_by=actor, requested_via='telegram')
    with AccountStore()._connect() as db:
        link_id = db.execute("SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?", (str(room),)).fetchone()[0]
    granted = chat_approval.allow_review_from_browser(actor, link_id, row['id'], row['version'], row['content_hash'])
    _out({'case': 'proposal', 'id': row['id'], 'state': row['state'], 'version': row['version'], 'granted': granted})


def proposal_state(pid):
    from assistant import proposals
    row = proposals.get(pid)
    from services.revisions import RevisionStore
    with RevisionStore(read_only=True)._connect() as journal:
        decisions = [dict(r) for r in journal.execute('SELECT * FROM proposal_decisions WHERE id=?', (pid,))]
    _out({'case': 'proposal-state', 'id': pid, 'state': row and row['state'], 'version': row and row['version'],
          'decisions': decisions, 'proposal': row})


def card(room, name, inputs, label, text='Synthetic qualification card request'):
    """Ask the agent lane for one action card in a Telegram room and keep it."""
    room = int(room)
    _enable(name)
    S.peers({'control': {'mode': 'action', 'action_name': name, 'action_inputs': json.loads(inputs)}})
    before = len(S.peers()['messages'])
    started = time.time()
    S.send(text + ' ' + label, room)
    keyboard = lambda m: (m['channel'] == 'telegram' and m['body'].get('chat_id') == str(room)
                          and m['body'].get('reply_markup', {}).get('inline_keyboard'))
    privacy = lambda m: (m['channel'] == 'telegram' and m['body'].get('chat_id') == str(room)
                         and 'is sent to and stored by Telegram' in m['body'].get('text', ''))
    first = S.wait(lambda: next((m for m in S.peers()['messages'][before:] if keyboard(m) or privacy(m)), None))
    notice = None
    if not keyboard(first):
        # The existing one-time proposal privacy notice; the operator asks again.
        notice = first['body']['text']
        before = len(S.peers()['messages'])
        S.send(text + ' ' + label + ' again', room)
    found = S.wait(lambda: next((m for m in S.peers()['messages'][before:] if keyboard(m)), None))
    S.peers({'control': {'mode': 'answer'}})
    value = {'room': room, 'card': found, 'name': name, 'inputs': json.loads(inputs), 'at': started, 'privacy_notice': notice}
    _save(label, value)
    _out({'case': 'card', 'label': label, 'card': found, 'elapsed': found['at'] - started})


def buttons(message):
    return [b for row in (message['body'].get('reply_markup') or {}).get('inline_keyboard', []) for b in row]


def tap(label, pattern='approve|confirm|apply', message_label=''):
    """Tap one button of a kept card; the native message identity is the card's own."""
    state = _load(label)
    message = _load(message_label)['message'] if message_label else state['card']
    button = next(b for b in buttons(message) if re.fullmatch(pattern, b['text'], re.I))
    now = S._ids.next()
    started = time.time()
    S.peers({'telegram': {'update_id': now, 'callback_query': {'id': 'synthetic-click-' + str(now),
        'from': {'id': state['room'], 'is_bot': False, 'language_code': 'en'}, 'data': button['callback_data'],
        'message': {'message_id': message['result']['message_id'], 'chat': {'id': state['room'], 'type': 'private'}}}}})
    _out({'case': 'tap', 'label': label, 'button': button['text'], 'at': started})


def find_button(label, pattern, keep, timeout='30'):
    """Find a later message in the card's room that offers a matching button (for Undo)."""
    state = _load(label)
    found = S.wait(lambda: next((m for m in reversed(S.peers()['messages']) if m['channel'] == 'telegram'
        and m['body'].get('chat_id') == str(state['room']) and m['at'] >= state['at']
        and any(re.fullmatch(pattern, b['text'], re.I) for b in buttons(m))), None), timeout=float(timeout))
    _save(keep, {'message': found})
    _out({'case': 'button-found', 'label': keep, 'message': found})


def send(room, text):
    S.send(text, int(room))
    _out({'case': 'sent', 'room': int(room), 'at': time.time()})


def facts(label):
    """Core truth for a kept card: the intent row, its turn and the native receipts."""
    state = _load(label)
    card = state['card']
    with AccountStore()._connect() as db:
        token = buttons(card)[0]['callback_data']
        receipts = [dict(r) for r in db.execute('SELECT receipt,item,action,used,expires FROM chat_decision_cards')]
        refs = [dict(r) for r in db.execute('SELECT r.*,t.state AS turn_state FROM agent_action_refs r JOIN agent_turns t ON t.turn_id=r.turn_id'
                                            ' WHERE t.conversation IN (SELECT conversation FROM agent_turns WHERE sender_link_id='
                                            '(SELECT id FROM chat_links WHERE channel=\'telegram\' AND external_id=?))', (str(state['room']),))]
        intents = [dict(r) for r in db.execute('SELECT id,name,state,result,created,updated FROM chat_action_intents WHERE room=?', (str(state['room']),))]
        queue = db.execute("SELECT count(*) FROM agent_queue WHERE conversation IN (SELECT conversation FROM agent_turns WHERE sender_link_id="
                           "(SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?))", (str(state['room']),)).fetchone()[0]
    _out({'case': 'facts', 'label': label, 'token_prefix': token[:6], 'refs': refs, 'intents': intents,
          'queue': queue, 'receipts': receipts})


def proposal_privacy(room):
    """Precondition: this link has already seen the one-time proposal privacy notice.

    Production records it when Ask AVA delivers the notice. The agent lane delivers the
    same notice text without recording it, so the fixture records it directly in Core.
    """
    room = int(room)
    from services import chat_links, chat_authority
    with AccountStore()._connect() as db:
        install = chat_links.active(db, 'telegram')
    person = chat_authority.resolve('telegram', str(room), generation=install['generation'],
                                    installation_binding=install['binding'])
    with AccountStore().transaction() as db:
        db.execute('INSERT OR REPLACE INTO chat_privacy_notices(link_id,account_version,generation) VALUES(?,?,?)',
                   (person.link_id, person.account_version, person.generation))
    _out({'case': 'proposal-privacy-precondition', 'room': room})

WA_USER = '12025550102@s.whatsapp.net'
WA_PROMPT = 'Reply directly to this message with "confirm"'


def wa_send(text, quoted=''):
    """One synthetic Evolution inbound; a quoted reply carries the card's native key id."""
    message = {'conversation': text}
    if quoted:
        message = {'extendedTextMessage': {'text': text, 'contextInfo': {'stanzaId': quoted}}}
    S.peers({'whatsapp': {'event': 'messages.upsert', 'instance': 'synthetic', 'data': {
        'instanceId': '00000000-0000-4000-8000-000000000001',
        'key': {'id': 'SYNTH' + str(time.time_ns()), 'remoteJid': WA_USER, 'fromMe': False},
        'message': message, 'messageTimestamp': int(time.time())}}})


def wa_find_card(label, since):
    """Keep the latest WhatsApp decision card sent since a time."""
    found = S.wait(lambda: next((m for m in reversed(S.peers()['messages']) if m['channel'] == 'whatsapp'
        and m['at'] >= float(since) and WA_PROMPT in m['body'].get('text', '')), None), timeout=60)
    _save(label, {'card': found, 'at': float(since)})
    _out({'case': 'wa-card', 'label': label, 'card': found})


def wa_card(label, inputs):
    _enable('agent.set_enabled')
    started = time.time()
    S.peers({'control': {'mode': 'action', 'action_name': 'agent.set_enabled', 'action_inputs': json.loads(inputs)}})
    try:
        for _ in range(3):
            wa_send('Synthetic WhatsApp card request ' + label)
            try:
                found = S.wait(lambda: next((m for m in S.peers()['messages'] if m['channel'] == 'whatsapp'
                    and m['at'] >= started and WA_PROMPT in m['body'].get('text', '')), None), timeout=20)
                break
            except AssertionError:
                continue
        else:
            raise AssertionError('no WhatsApp decision card')
    finally:
        S.peers({'control': {'mode': 'answer'}})
    _save(label, {'card': found, 'at': started})
    _out({'case': 'wa-card', 'label': label, 'card': found, 'elapsed': found['at'] - started})


def wa_reply(label, text='confirm'):
    state = _load(label)
    started = time.time()
    wa_send(text, state['card']['result']['key']['id'])
    _out({'case': 'wa-reply', 'label': label, 'at': started})


def wa_messages(since):
    _out({'case': 'wa-messages', 'messages': [m for m in S.peers()['messages']
                                             if m['channel'] == 'whatsapp' and m['at'] >= float(since)]})


if __name__ == '__main__':
    globals()[sys.argv[1]](*sys.argv[2:])

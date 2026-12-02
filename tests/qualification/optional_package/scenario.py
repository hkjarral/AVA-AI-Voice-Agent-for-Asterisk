"""Run inside the real Admin image; native ingress and assertions use its real stores."""
import json
import os
from contextlib import closing
import time
import urllib.request
import urllib.parse
from services import chat_links
from services.accounts import AccountStore
from native_ids import NativeIds
_ids = NativeIds()


def peers(body=None):
    raw = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(os.getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090') + '/fixture/state', data=raw,
        headers={'Content-Type': 'application/json'})
    return json.load(urllib.request.urlopen(request, timeout=5))


def wait(check, timeout=70):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.2)
    raise AssertionError('synthetic scenario deadline expired')


def send(text, room=10001):
    now = _ids.next()
    peers({'telegram': {'update_id': now, 'message': {'message_id': now, 'date': int(time.time()),
        'chat': {'id': room, 'type': 'private'}, 'from': {'id': room, 'is_bot': False, 'language_code': 'en'},
        'text': text}}})


def link():
    d = AccountStore()._connect()
    owner = d.execute("SELECT id FROM accounts WHERE username='synthetic-operator'").fetchone()[0]
    for room in range(10001, 10002):
        if not chat_links.resolve_account('telegram', str(room)):
            code = chat_links.issue(owner, 'telegram')['code']
            send('/start ' + code, room)
            wait(lambda: chat_links.resolve_account('telegram', str(room)))
    return owner


def answer():
    link()
    before = len(peers()['messages'])
    rejected_before = peers()['counters']['signed_rejected']
    send('Synthetic qualification greeting')
    row = wait(lambda: next((m for m in peers()['messages'][before:]
        if m['channel'] == 'telegram' and 'Synthetic offline answer.' in m['body'].get('text', '')), None))
    assert peers()['counters']['signed_rejected'] == rejected_before
    print(json.dumps({'result': 'pass', 'layer': 'compose', 'case': 'native-signed-answer', 'message': row}))


def action():
    from services import chat_action_settings
    from services.principal import Principal
    owner = link()
    account = AccountStore().get(owner)
    actor = Principal('user', account.id, account.username, account.capabilities, True)
    view = chat_action_settings.read()
    row = next(r for r in view['actions'] if r['name'] == 'agent.set_enabled')
    chat_action_settings.configure_action('agent.set_enabled', True, expected=row['version'], actor=actor)
    before = len(peers()['messages'])
    peers({'control': {'mode': 'action'}})
    send('Synthetic qualification: disable the synthetic secondary agent')
    card = wait(lambda: next((m for m in peers()['messages'][before:]
        if m['channel'] == 'telegram' and m['body'].get('reply_markup', {}).get('inline_keyboard')), None))
    buttons = card['body']['reply_markup']['inline_keyboard']
    button = next(b for row in buttons for b in row if b['text'].lower() in ('approve', 'confirm'))
    now = _ids.next()
    peers({'telegram': {'update_id': now, 'callback_query': {'id': 'synthetic-click-' + str(now),
        'from': {'id': 10001, 'is_bot': False, 'language_code': 'en'}, 'data': button['callback_data'],
        'message': {'message_id': card['result']['message_id'], 'chat': {'id': 10001, 'type': 'private'}}}}})
    from agents_store import AgentsStore
    def changed():
        with AgentsStore() as store:
            return not store.get_by_slug('synthetic_secondary')['is_active']
    wait(changed)
    outcome = wait(lambda: next((m for m in peers()['messages'][before:]
        if m['channel'] == 'telegram' and 'AVA confirmed' in m['body'].get('text', '')), None))
    print(json.dumps({'case': 'flow1', 'result': 'pass', 'layer': 'compose', 'outcome': outcome}))


def prepare_action(name, inputs, room=10001):
    from services import chat_action_settings
    from services.principal import Principal
    owner = link()
    account = AccountStore().get(owner)
    actor = Principal('user', account.id, account.username, account.capabilities, True)
    row = next(r for r in chat_action_settings.read()['actions'] if r['name'] == name)
    chat_action_settings.configure_action(name, True, expected=row['version'], actor=actor)
    before = len(peers()['messages'])
    peers({'control': {'mode': 'action', 'action_name': name, 'action_inputs': inputs}})
    send('Synthetic qualification action ' + name, room)
    return wait(lambda: next((m for m in peers()['messages'][before:] if m['channel'] == 'telegram'
        and m['body'].get('chat_id') == str(room) and m['body'].get('reply_markup', {}).get('inline_keyboard')), None))


def confirm(card, room=10001):
    buttons = card['body']['reply_markup']['inline_keyboard']
    button = next(b for row in buttons for b in row if b['text'].lower() in ('approve', 'confirm'))
    now = _ids.next()
    peers({'telegram': {'update_id': now, 'callback_query': {'id': 'synthetic-click-' + str(now),
        'from': {'id': room, 'is_bot': False, 'language_code': 'en'}, 'data': button['callback_data'],
        'message': {'message_id': card['result']['message_id'], 'chat': {'id': room, 'type': 'private'}}}}})


def expiry_start():
    from pathlib import Path
    card = prepare_action('agent.set_enabled', {'slug': 'synthetic_secondary', 'enabled': True})
    Path('/app/project/expiry.synthetic.json').write_text(json.dumps({'card': card, 'started_at': time.time()}))
    print(json.dumps({'case': 'flow3-start', 'result': 'pending', 'layer': 'compose', 'card': card}))


def expiry_finish():
    from pathlib import Path
    state = json.loads(Path('/app/project/expiry.synthetic.json').read_text())
    assert time.time() >= state['started_at'] + 601, 'real card TTL has not elapsed'
    from agents_store import AgentsStore
    with AgentsStore() as agents:
        assert not agents.get_by_slug('synthetic_secondary')['is_active']
    d = AccountStore()._connect()
    assert not d.execute("SELECT 1 FROM chat_action_intents WHERE name='agent.set_enabled' AND state='done' AND created>?", (state['started_at'],)).fetchone()
    peers({'control': {'mode': 'answer'}})
    before = len(peers()['messages'])
    send('Synthetic new request after approval expiry')
    wait(lambda: next((m for m in peers()['messages'][before:] if m['channel'] == 'telegram'
        and 'Synthetic offline answer.' in m['body'].get('text', '')), None))
    print(json.dumps({'case': 'flow3', 'result': 'pass', 'layer': 'compose', 'elapsed': time.time() - state['started_at']}))


def native_channels():
    owner = link()
    peers({'control': {'mode': 'answer'}})
    d = AccountStore()._connect()
    def slack_send(text):
        stamp = str(_ids.next())
        peers({'slack': {'type': 'events_api', 'envelope_id': 'synthetic-' + stamp,
            'payload': {'type': 'event_callback', 'team_id': 'TSYNTH', 'api_app_id': 'ASYNTH',
                'event_id': 'Ev' + stamp, 'event_time': int(time.time()),
                'authorizations': [{'is_bot': True, 'is_enterprise_install': False,
                    'user_id': 'USYNTHBOT', 'team_id': 'TSYNTH'}],
                'event': {'type': 'message', 'channel_type': 'im', 'channel': 'DSYNTH',
                    'user': 'USYNTHUSER', 'ts': f'{int(time.time())}.000001', 'text': text}}}})
    def whatsapp_send(text):
        peers({'whatsapp': {'event': 'messages.upsert', 'instance': 'synthetic',
            'data': {'instanceId': '00000000-0000-4000-8000-000000000001',
                'key': {'id': 'SYNTH' + str(time.time_ns()), 'remoteJid': '12025550102@s.whatsapp.net',
                        'fromMe': False}, 'message': {'conversation': text}, 'messageTimestamp': int(time.time())}}})
    for channel, external, send_native in (('slack', 'USYNTHUSER', slack_send),
            ('whatsapp', '12025550102@s.whatsapp.net', whatsapp_send)):
        if not chat_links.resolve_account(channel, external):
            account = AccountStore().get_by_username('synthetic-' + channel)
            if account is None:
                import secrets
                account = AccountStore().create('synthetic-' + channel, secrets.token_urlsafe(24), 'admin')
            code = chat_links.issue(account.id, channel)['code']
            send_native(code)
            wait(lambda: chat_links.resolve_account(channel, external))
        before = len(peers()['messages'])
        for attempt in range(3):
            start = len(peers()['messages'])
            send_native('Synthetic native qualification greeting')
            delivered = wait(lambda: next((m for m in peers()['messages'][start:] if m['channel'] == channel), None))
            if 'Synthetic offline answer.' in json.dumps(delivered['body']):
                break
        else:
            raise AssertionError('native channel never answered after onboarding')
        print(json.dumps({'case': 'native-' + channel, 'result': 'pass', 'layer': 'compose'}))


def link_room(room):
    import secrets
    if not chat_links.resolve_account('telegram', str(room)):
        store = AccountStore()
        account = store.get_by_username('synthetic-room-' + str(room))
        if account is None:
            account = store.create('synthetic-room-' + str(room), secrets.token_urlsafe(24), 'admin')
        send('/start ' + chat_links.issue(account.id, 'telegram')['code'], room)
        wait(lambda: chat_links.resolve_account('telegram', str(room)))
        # The first ordinary message may be the existing privacy disclosure.
        peers({'control': {'mode': 'answer'}})
        before = len(peers()['messages'])
        send('Synthetic onboarding warmup', room)
        # Wait for the warmup's own answer so no later request queues behind it.
        wait(lambda: next((m for m in peers()['messages'][before:] if m['channel'] == 'telegram'
            and m['body'].get('chat_id') == str(room) and m['body'].get('text') == 'Synthetic offline answer.'), None))


def restart_prepare():
    from pathlib import Path
    import docker
    with AccountStore()._connect() as db:
        existing = [int(r[0]) for r in db.execute("SELECT external_id FROM chat_links WHERE channel='telegram'") if r[0].isdigit() and 10051 <= int(r[0]) < 10080]
    room = max(existing, default=10050) + 1
    link_room(room)
    with closing(docker.from_env(timeout=3)) as client:
        container = client.containers.get('admin_ui')
        identity = {'container_id': container.id, 'started_at': container.attrs['State']['StartedAt']}
    card = prepare_action('service.restart', {'service': 'admin_ui'}, room=room)
    Path('/app/project/restart.synthetic.json').write_text(json.dumps({'card': card,
        'room': room, 'identity': identity, 'prepared_at': time.time()}))
    print(json.dumps({'case': 'restart-prepared', 'result': 'pending', 'layer': 'compose', 'card': card, 'identity': identity}))


def restart_confirm():
    from pathlib import Path
    state = json.loads(Path('/app/project/restart.synthetic.json').read_text())
    confirm(state['card'], state['room'])
    print(json.dumps({'case': 'restart-confirmed', 'result': 'pending', 'layer': 'compose'}))


def restart_finish():
    from pathlib import Path
    import docker
    state = json.loads(Path('/app/project/restart.synthetic.json').read_text())
    with closing(docker.from_env(timeout=3)) as client:
        container = client.containers.get('admin_ui')
        assert container.id == state['identity']['container_id']
        assert container.attrs['State']['StartedAt'] != state['identity']['started_at']
    outcome = wait(lambda: next((m for m in peers()['messages'] if m['channel'] == 'telegram'
        and m['body'].get('chat_id') == str(state['room']) and m['at'] >= state['prepared_at']
        and 'AVA confirmed' in m['body'].get('text', '')), None), timeout=100)
    d = AccountStore()._connect()
    intent = dict(d.execute("SELECT * FROM chat_action_intents WHERE name='service.restart' ORDER BY created DESC LIMIT 1").fetchone())
    assert intent['state'] == 'done' and 'restart verified' in intent['result']
    print(json.dumps({'case': 'admin-restart-action', 'result': 'pass', 'layer': 'compose',
        'outcome': outcome, 'core_intent': intent, 'before_identity': state['identity']}))


def toggle_secondary():
    """Request the opposite of the seeded agent's current state so Core prepares a real card."""
    from agents_store import AgentsStore
    with AgentsStore() as store:
        current = bool(store.get_by_slug('synthetic_secondary')['is_active'])
    return {'slug': 'synthetic_secondary', 'enabled': not current}


def combined_prepare():
    from pathlib import Path
    with AccountStore()._connect() as db:
        existing = [int(r[0]) for r in db.execute("SELECT external_id FROM chat_links WHERE channel='telegram'") if r[0].isdigit() and 10081 <= int(r[0]) < 10090]
    room = max(existing, default=10080) + 1
    link_room(room)
    inputs = toggle_secondary()
    card = prepare_action('agent.set_enabled', inputs, room=room)
    send('Synthetic message queued behind pending card', room)
    def queued():
        with AccountStore()._connect() as db:
            return db.execute("SELECT count(*) FROM agent_queue WHERE conversation IN (SELECT conversation FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?))", (str(room),)).fetchone()[0]
    queued_before=wait(queued)
    with AccountStore()._connect() as db:
        intents=[dict(r) for r in db.execute("SELECT id,state,deadline,created,updated FROM chat_action_intents WHERE room=? AND state='draft'",(str(room),))]
    assert intents
    Path('/app/project/combined.synthetic.json').write_text(json.dumps({'room': room, 'card': card, 'inputs': inputs, 'intents':intents, 'queued_before_restart':queued_before, 'at': time.time()}))
    print(json.dumps({'case': 'D4-prepared', 'result': 'pending', 'layer': 'compose', 'card': card}))


def combined_queue_start():
    from pathlib import Path
    with AccountStore()._connect() as db:
        existing = [int(r[0]) for r in db.execute("SELECT external_id FROM chat_links WHERE channel='telegram'") if r[0].isdigit() and 10111 <= int(r[0]) < 10150]
    room = max(existing, default=10110) + 1
    link_room(room)
    peers({'control': {'mode': 'answer', 'hold_queue': True}})
    prior = peers()['counters']['complete']
    send('Synthetic restart queue hold', room)
    wait(lambda: peers()['counters']['complete'] > prior)
    send('Synthetic restart queue followup', room)
    def queued():
        with AccountStore()._connect() as db:
            return db.execute("SELECT count(*) FROM agent_queue WHERE conversation IN (SELECT conversation FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?))", (str(room),)).fetchone()[0]
    wait(queued)
    Path('/app/project/combined-queue.synthetic.json').write_text(json.dumps({'room': room, 'at': time.time(), 'prior_answers': len([m for m in peers()['messages'] if m['channel']=='telegram' and m['body'].get('chat_id')==str(room) and m['body'].get('text')=='Synthetic offline answer.'])}))
    print(json.dumps({'case': 'D4-runnable-queue-created', 'result': 'pending', 'layer': 'compose'}))


def combined_release():
    peers({'control': {'mode': 'answer', 'hold_queue': False, 'completion_delay': 0}})
    print(json.dumps({'case': 'D4-fault-released', 'result': 'pending', 'layer': 'compose'}))


def combined_result_prepare():
    from pathlib import Path
    with AccountStore()._connect() as db:
        existing = [int(r[0]) for r in db.execute("SELECT external_id FROM chat_links WHERE channel='telegram'") if r[0].isdigit() and 10091 <= int(r[0]) < 10110]
    room = max(existing, default=10090) + 1
    link_room(room)
    inputs = toggle_secondary()
    card = prepare_action('agent.set_enabled', inputs, room=room)
    Path('/app/project/combined-result.synthetic.json').write_text(json.dumps({'room': room, 'card': card, 'inputs': inputs, 'at': time.time()}))
    print(json.dumps({'case': 'D4-result-prepared', 'result': 'pending', 'layer': 'compose'}))


def combined_result_confirm():
    from pathlib import Path
    state = json.loads(Path('/app/project/combined-result.synthetic.json').read_text())
    confirm(state['card'], state['room'])
    def due():
        with AccountStore()._connect() as db:
            rows = [dict(r) for r in db.execute("SELECT r.* FROM agent_replies r JOIN agent_turns t ON t.turn_id=r.turn_id JOIN chat_links l ON l.id=t.sender_link_id WHERE l.channel='telegram' AND l.external_id=? AND r.kind='final' AND r.delivery='due'", (str(state['room']),))]
            return rows if rows else None
    rows = wait(due, timeout=60)
    assert len(rows) == 1 and 'AVA confirmed' in rows[0]['text']
    from agents_store import AgentsStore
    with AgentsStore() as store:
        assert bool(store.get_by_slug('synthetic_secondary')['is_active']) == state['inputs']['enabled']
    state['outbox'] = rows[0]
    Path('/app/project/combined-result.synthetic.json').write_text(json.dumps(state))
    print(json.dumps({'case': 'D4-real-result-due', 'result': 'pending', 'layer': 'compose', 'outbox': rows[0]}))


def _lapsed_actions(db, ids):
    """A restarted card has an expired outcome and no live draft or chat wait."""
    assert ids
    marks=','.join('?'*len(ids))
    assert not db.execute('SELECT 1 FROM chat_action_intents WHERE id IN ('+marks+')',ids).fetchall()
    rows=db.execute('SELECT ref_id,outcome FROM agent_resumes WHERE ref_id IN ('+marks+')',ids).fetchall()
    assert len(rows)==len(ids) and {r['ref_id'] for r in rows}==set(ids) and all(r['outcome']=='expired' for r in rows)
    turns=db.execute('SELECT t.state FROM agent_turns t JOIN agent_action_refs r ON r.turn_id=t.turn_id WHERE r.ref_id IN ('+marks+')',ids).fetchall()
    assert len(turns)==len(ids) and all(r['state']=='failed' for r in turns)
    return [dict(r) for r in rows]


def combined_finish():
    from pathlib import Path
    state = json.loads(Path('/app/project/combined.synthetic.json').read_text())
    with AccountStore()._connect() as db:
        before = [dict(r) for r in db.execute("SELECT id,state,deadline,created,updated FROM chat_action_intents WHERE room=?", (str(state['room']),))]
        queue_before = db.execute('SELECT count(*) FROM agent_queue').fetchone()[0]
    started = time.time()
    confirm(state['card'], state['room'])
    wording = 'That card is for another chat or has expired. Repeat your request to get a new one.'
    reply = wait(lambda: next((m for m in peers()['messages'] if m['at'] >= started
        and m['channel'] == 'telegram' and m['body'].get('chat_id') == str(state['room'])
        and m['body'].get('text') == wording), None), timeout=15)
    with AccountStore()._connect() as db:
        after = [dict(r) for r in db.execute("SELECT id,state,deadline,created,updated FROM chat_action_intents WHERE room=?", (str(state['room']),))]
        expired=_lapsed_actions(db,[i['id'] for i in state['intents']])
    assert after == before == []
    assert state['queued_before_restart'] >= 1
    from agents_store import AgentsStore
    with AgentsStore() as store:
        active_after = bool(store.get_by_slug('synthetic_secondary')['is_active'])
    result = json.loads(Path('/app/project/combined-result.synthetic.json').read_text())
    assert active_after == result['inputs']['enabled']
    queue = json.loads(Path('/app/project/combined-queue.synthetic.json').read_text())
    queue_answers = wait(lambda: [m for m in peers()['messages'] if m['channel']=='telegram' and m['body'].get('chat_id')==str(queue['room']) and m['body'].get('text')=='Synthetic offline answer.'][queue['prior_answers']:] or None, timeout=15)
    wait(lambda: len([m for m in peers()['messages'] if m['channel']=='telegram' and m['body'].get('chat_id')==str(queue['room']) and m['body'].get('text')=='Synthetic offline answer.']) == queue['prior_answers'] + 2, timeout=15)
    delivered = wait(lambda: [m for m in peers()['messages'] if m['channel'] == 'telegram'
        and m['body'].get('chat_id') == str(result['room']) and m['body'].get('text') == result['outbox']['text']], timeout=15)
    assert len(delivered) == 1
    state.update({'unknown_reply': reply, 'original_core': state['intents'], 'expired_outcomes':expired, 'queue_count': queue_before,
                  'result_delivery': delivered[0], 'unknown_reply_elapsed': reply['at'] - started})
    Path('/app/project/combined.synthetic.json').write_text(json.dumps(state))
    print(json.dumps({'case': 'D4-restart', 'result': 'pass', 'layer': 'compose',
        'unknown_card': 'expired wording; old draft lapsed and originating chat wait closed',
        'queued_state_count': queue_before, 'undelivered_result_delivered_once': True,
        'unknown_reply_elapsed': reply['at'] - started}))


def capacity():
    import secrets
    store = AccountStore()
    with store._connect() as db:
        existing = [int(r[0].rsplit('-', 1)[-1]) for r in db.execute("SELECT username FROM accounts WHERE username LIKE 'synthetic-capacity-%'")]
    first = max(existing, default=10001) + 10
    rooms = range(first, first + 5)
    peers({'control': {'mode': 'answer', 'completion_delay': 0}})
    for room in rooms:
        if not chat_links.resolve_account('telegram', str(room)):
            account = store.get_by_username('synthetic-capacity-' + str(room))
            if account is None:
                account = store.create('synthetic-capacity-' + str(room), secrets.token_urlsafe(24), 'admin')
            send('/start ' + chat_links.issue(account.id, 'telegram')['code'], room)
            wait(lambda: chat_links.resolve_account('telegram', str(room)))
        before = len(peers()['messages'])
        send('Synthetic capacity warmup', room)
        # A first message may get the privacy disclosure; wait for the warmup's own answer.
        wait(lambda: next((m for m in peers()['messages'][before:] if m['channel'] == 'telegram'
            and m['body'].get('chat_id') == str(room) and m['body'].get('text') == 'Synthetic offline answer.'), None))
    before = len(peers()['messages'])
    peers({'control': {'completion_delay': 2}})
    started = time.time()
    for turn in range(4):
        for room in rooms:
            send('Synthetic capacity turn ' + str(turn), room)
    def answers():
        rows = [m for m in peers()['messages'][before:] if m['channel'] == 'telegram'
            and m['body'].get('chat_id') in {str(r) for r in rooms}
            and 'Synthetic offline answer.' in m['body'].get('text', '')]
        return rows if len(rows) == 20 else None
    rows = wait(answers, timeout=220)
    peers({'control': {'completion_delay': 0}})
    by_room = {str(room): len([m for m in rows if m['body']['chat_id'] == str(room)]) for room in rooms}
    assert set(by_room.values()) == {4}
    print(json.dumps({'case': 'D2', 'result': 'pass', 'layer': 'image',
        'turns': 20, 'chats': 5, 'per_room': by_room, 'elapsed': time.time() - started,
        'delivery_times': [m['at'] for m in rows], 'capacity_contract': 'existing 8 request / 4 completion semaphores; unbounded spawn'}))


def engine_auth():
    from services.engine_pairing import signed_json_request
    import urllib.error
    url = 'http://127.0.0.1:15000/assistant/complete'
    def post(raw, headers):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, data=raw, headers=headers), timeout=5).status
        except urllib.error.HTTPError as exc:
            return exc.code
    body = {'messages': [], 'tools': []}
    assert post(b'{}', {'Content-Type': 'application/json'}) == 401
    raw, headers = signed_json_request('POST', url, body)
    bad = {**headers, 'X-AVA-Signature': '0' * 128}
    assert post(raw, bad) == 401
    raw, headers = signed_json_request('POST', url, body)
    assert post(raw, headers) == 200
    assert post(raw, headers) == 401
    print(json.dumps({'case': 'fake-engine-auth', 'result': 'pass', 'layer': 'compose',
                      'rejections': ['missing', 'bad', 'replay']}))


def ask():
    """Send one native message and wait for a reply containing an expected fixed text."""
    import sys
    room, text = int(sys.argv[2]), sys.argv[3]
    expect = sys.argv[4] if len(sys.argv) > 4 else ''
    timeout = float(sys.argv[5]) if len(sys.argv) > 5 else 70
    link() if room == 10001 else link_room(room)
    with AccountStore()._connect() as db:
        turns = lambda: db.execute("SELECT count(*) FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?)", (str(room),)).fetchone()[0]
        turns_before = turns()
    before, started = len(peers()['messages']), time.time()
    send(text, room)
    row = wait(lambda: next((m for m in peers()['messages'][before:] if m['channel'] == 'telegram'
        and m['body'].get('chat_id') == str(room) and expect in m['body'].get('text', '')), None), timeout)
    with AccountStore()._connect() as db:
        turns_after = db.execute("SELECT count(*) FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?)", (str(room),)).fetchone()[0]
    print(json.dumps({'case': 'ask', 'room': room, 'reply': row, 'elapsed': row['at'] - started,
                      'agent_lane': turns_after > turns_before}))


def control():
    import sys
    print(json.dumps({'case': 'control', 'control': peers({'control': json.loads(sys.argv[2])})['control']}))


def account_import():
    """Export a credential-inclusive configuration ZIP and import it through the real Admin API."""
    import io
    import secrets
    import urllib.error
    import zipfile
    base = 'http://127.0.0.1:3003'
    store = AccountStore()
    name = 'synthetic-import-' + secrets.token_hex(3)
    password = secrets.token_urlsafe(24)  # synthetic, never printed
    store.create(name, password, 'admin')

    def call(path, data=None, headers=None, method=None):
        request = urllib.request.Request(base + path, data=data, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    form = urllib.parse.urlencode({'username': name, 'password': password}).encode()
    status, body = call('/api/auth/login', form, {'Content-Type': 'application/x-www-form-urlencoded'})
    assert status == 200, status
    token = json.loads(body)['access_token']
    auth = {'Authorization': 'Bearer ' + token}
    status, archive = call('/api/config/export?include_secrets=true', json.dumps({'password': password}).encode(),
                           {**auth, 'Content-Type': 'application/json'})
    assert status == 200, status
    members = zipfile.ZipFile(io.BytesIO(archive)).namelist()
    with closing(store._connect()) as db:
        before = {'token_versions': {r[0]: r[1] for r in db.execute('SELECT username,token_version FROM accounts')},
                  'service_tokens': sorted((r[0], __import__('hashlib').sha256((r[1] or '').encode()).hexdigest()[:12]) for r in db.execute('SELECT name,token_hash FROM service_tokens')) if db.execute(
                      "SELECT 1 FROM sqlite_master WHERE name='service_tokens'").fetchone() else None,
                  'links': db.execute('SELECT count(*) FROM chat_links').fetchone()[0]}
    boundary = 'synthetic' + secrets.token_hex(8)
    parts = [('--' + boundary + '\r\nContent-Disposition: form-data; name="password"\r\n\r\n' + password + '\r\n').encode(),
             ('--' + boundary + '\r\nContent-Disposition: form-data; name="file"; filename="backup.zip"\r\n'
              'Content-Type: application/zip\r\n\r\n').encode() + archive + b'\r\n',
             ('--' + boundary + '--\r\n').encode()]
    status, body = call('/api/config/import', b''.join(parts), {**auth, 'Content-Type': 'multipart/form-data; boundary=' + boundary})
    imported = status
    old_session, _ = call('/api/auth/me', headers=auth)
    status, body2 = call('/api/auth/login', form, {'Content-Type': 'application/x-www-form-urlencoded'})
    relogin = status
    with closing(store._connect()) as db:
        after = {'token_versions': {r[0]: r[1] for r in db.execute('SELECT username,token_version FROM accounts')},
                 'service_tokens': sorted((r[0], __import__('hashlib').sha256((r[1] or '').encode()).hexdigest()[:12]) for r in db.execute('SELECT name,token_hash FROM service_tokens')) if db.execute(
                     "SELECT 1 FROM sqlite_master WHERE name='service_tokens'").fetchone() else None,
                 'links': db.execute('SELECT count(*) FROM chat_links').fetchone()[0]}
    print(json.dumps({'case': 'account-import', 'import_status': imported, 'import_message': body.decode()[:300],
                      'archive_has_accounts': 'operator/accounts.json' in members, 'old_session_status': old_session,
                      'relogin_status': relogin, 'before': before, 'after': after}))


def _slack_dm(text):
    stamp = str(_ids.next())
    peers({'slack': {'type': 'events_api', 'envelope_id': 'synthetic-' + stamp,
        'payload': {'type': 'event_callback', 'team_id': 'TSYNTH', 'api_app_id': 'ASYNTH',
            'event_id': 'Ev' + stamp, 'event_time': int(time.time()),
            'authorizations': [{'is_bot': True, 'is_enterprise_install': False, 'user_id': 'USYNTHBOT', 'team_id': 'TSYNTH'}],
            'event': {'type': 'message', 'channel_type': 'im', 'channel': 'DSYNTH',
                'user': 'USYNTHUSER', 'ts': f'{int(time.time())}.{int(stamp) % 1000000:06d}', 'text': text}}}})


def slack_card_prepare():
    """A real Slack confirmation card from the package, kept for a tap after a restart."""
    from pathlib import Path
    from services import chat_action_settings
    from services.principal import Principal
    native_channels()  # links the synthetic Slack user through the real onboarding path
    account = AccountStore().get_by_username('synthetic-slack')
    actor = Principal('user', account.id, account.username, account.capabilities, True)
    row = next(r for r in chat_action_settings.read()['actions'] if r['name'] == 'agent.set_enabled')
    chat_action_settings.configure_action('agent.set_enabled', True, expected=row['version'], actor=actor)
    inputs = toggle_secondary()
    before, began = len(peers()['messages']), int(time.time()) - 1
    peers({'control': {'mode': 'action', 'action_name': 'agent.set_enabled', 'action_inputs': inputs}})
    _slack_dm('Synthetic Slack qualification action')
    def card():
        for m in peers()['messages'][before:]:
            if m['channel'] != 'slack':
                continue
            for block in m['body'].get('blocks') or []:
                for element in block.get('elements') or []:
                    if isinstance(element, dict) and element.get('action_id') == 'confirm':
                        return m, element
    message, button = wait(card)
    peers({'control': {'mode': 'answer'}})
    with AccountStore()._connect() as db:
        intents = [dict(r) for r in db.execute("SELECT id,state,deadline FROM chat_action_intents WHERE name='agent.set_enabled' AND created>=? ORDER BY created", (began,))]
    assert intents and all(i['state'] == 'draft' for i in intents)
    Path('/app/project/slack-card.synthetic.json').write_text(json.dumps({'ts': message['result']['ts'], 'token': button['value'],
        'thread_ts': message['body'].get('thread_ts'), 'intents': intents, 'at': time.time()}))
    print(json.dumps({'case': 'slack-card-prepared', 'result': 'pending', 'layer': 'compose', 'intents': intents}))


def slack_card_tap():
    """Tap the pre-restart Slack card: expired wording, lapsed draft and no execution."""
    from pathlib import Path
    state = json.loads(Path('/app/project/slack-card.synthetic.json').read_text())
    started = time.time()
    message = {'ts': state['ts'], 'bot_id': 'BSYNTH'}
    if state.get('thread_ts'):
        message['thread_ts'] = state['thread_ts']
    peers({'slack': {'type': 'interactive', 'envelope_id': 'synthetic-tap-' + str(_ids.next()),
        'payload': {'type': 'block_actions', 'api_app_id': 'ASYNTH', 'team': {'id': 'TSYNTH'},
            'user': {'id': 'USYNTHUSER', 'team_id': 'TSYNTH'}, 'channel': {'id': 'DSYNTH'}, 'message': message,
            'container': {'type': 'message', 'channel_id': 'DSYNTH', 'message_ts': state['ts']},
            'actions': [{'type': 'button', 'action_id': 'confirm', 'action_ts': f'{int(time.time())}.000001', 'value': state['token']}]}}})
    wording = 'That card is for another chat or has expired. Repeat your request to get a new one.'
    reply = wait(lambda: next((m for m in peers()['messages'] if m['channel'] == 'slack' and m['at'] >= started
        and m['body'].get('text') == wording), None), timeout=15)
    time.sleep(5)
    with AccountStore()._connect() as db:
        intents = [dict(r) for r in db.execute("SELECT id,state,deadline FROM chat_action_intents WHERE id IN (%s)" % ','.join('?' * len(state['intents'])),
                                               [i['id'] for i in state['intents']])] if state['intents'] else []
        expired=_lapsed_actions(db,[i['id'] for i in state['intents']])
    assert intents == []
    print(json.dumps({'case': 'D4-slack-unknown-tap', 'result': 'pass', 'layer': 'compose',
                      'reply_elapsed': reply['at'] - started, 'expired_outcomes':expired, 'old_drafts_lapsed':True}))


def lifecycle_business_send(text='Synthetic normal inbound after keep'):
    peers({'whatsapp':{'event':'messages.upsert','instance':'synthetic','data':{
        'instanceId':'00000000-0000-4000-8000-000000000001',
        'key':{'id':'SYNTH'+str(time.time_ns()),'remoteJid':'12025550102@s.whatsapp.net','fromMe':False},
        'message':{'conversation':text},'messageTimestamp':int(time.time())}}})


def lifecycle_business_prepare():
    from services import chat_channels
    import secrets
    store=AccountStore();peers({'control':{'mode':'answer','evolution_mode':'WHATSAPP-BUSINESS'}})
    with store._connect() as db:
        row=db.execute("SELECT * FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()
        settings=json.loads(row['settings'])
    owner=store.get_by_username('synthetic-business') or store.create('synthetic-business',secrets.token_urlsafe(24),'admin')
    chat_channels.configure('whatsapp',{'expected':row['generation'],'enabled':True,**settings,'mode':'WHATSAPP-BUSINESS'},actor=owner.id)
    # Ready only once the reconfigured adapter answers a native inbound: an earlier mode's
    # stale 'ready' health must not count.
    started=time.time()
    for _ in range(35):
        lifecycle_business_send('Synthetic cloud readiness')
        time.sleep(2)
        with store._connect() as db:
            current=db.execute("SELECT health FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()[0]
        answered=any(m['channel']=='whatsapp' and m['at']>=started for m in peers()['messages'])
        if current and json.loads(current).get('state')=='ready' and answered:break
    else:raise AssertionError('synthetic Business adapter did not verify native inbound')
    lifecycle_business_send(chat_links.issue(owner.id,'whatsapp')['code'])
    wait(lambda:chat_links.resolve_account('whatsapp','12025550102@s.whatsapp.net'))
    peers({'control':{'mode':'action','action_name':'agent.set_enabled','action_inputs':toggle_secondary()}})
    for _ in range(3):
        lifecycle_business_send('Synthetic pending action for removal')
        time.sleep(3)
        with store._connect() as db:
            pending=db.execute("SELECT count(*) FROM chat_action_intents WHERE channel='whatsapp' AND state='draft'").fetchone()[0]
        if pending:break
    assert pending
    print(json.dumps({'case':'lifecycle-business-pending','result':'pass','layer':'compose'}))


def lifecycle_business_resume():
    peers({'control':{'mode':'answer','evolution_mode':'WHATSAPP-BUSINESS'}})
    started=time.time()
    for _ in range(20):
        lifecycle_business_send()
        time.sleep(2)
        if any(m['channel']=='whatsapp' and m['at']>=started and 'Synthetic offline answer.' in m['body'].get('text','') for m in peers()['messages']):break
    else:raise AssertionError('ordinary Business inbound did not resume')
    replies=[m for m in peers()['messages'] if m['channel']=='whatsapp' and m['at']>=started]
    assert sum(m['body'].get('text','').startswith('AVA is back.') for m in replies)==1
    second=time.time();lifecycle_business_send('Synthetic second authorized Business inbound')
    wait(lambda:any(m['channel']=='whatsapp' and m['at']>=second and m['body'].get('text')=='Synthetic offline answer.' for m in peers()['messages']))
    print(json.dumps({'case':'lifecycle-business-inbound','result':'pass','layer':'compose'}))


if __name__ == '__main__':
    import sys
    globals()[sys.argv[1] if len(sys.argv) > 1 else 'answer']()

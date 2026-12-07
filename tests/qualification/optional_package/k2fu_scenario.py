"""K2 follow-up helpers run inside the real Admin image. Synthetic data only.

Invoked as ``python /fixture/k2fu_scenario.py <name> [args...]``; every helper prints
one JSON line. Secrets created here are synthetic, kept in the disposable project
volume and never printed.
"""
import json
from pathlib import Path
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import scenario as S
from services.accounts import AccountStore

STATE = Path('/app/project')
BASE = 'http://127.0.0.1:3003'


def _out(value):
    print(json.dumps(value, default=str))


def _call(path, data=None, headers=None):
    request = urllib.request.Request(BASE + path, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _session():
    """A synthetic named administrator for reading Admin's own HTTP API."""
    path = STATE / 'k2fu-page-reader.json'
    if not path.exists():
        password = secrets.token_urlsafe(24)
        AccountStore().create('synthetic-page-reader', password, 'admin')
        path.write_text(json.dumps({'password': password}))
    password = json.loads(path.read_text())['password']
    form = urllib.parse.urlencode({'username': 'synthetic-page-reader', 'password': password}).encode()
    status, body = _call('/api/auth/login', form, {'Content-Type': 'application/x-www-form-urlencoded'})
    assert status == 200, status
    return {'Authorization': 'Bearer ' + json.loads(body)['access_token']}


def page_summary():
    """GET /api/ava-bot/summary exactly as the AVA Bot page does."""
    auth = _session()
    started = time.time()
    status, body = _call('/api/ava-bot/summary', headers=auth)
    value = json.loads(body) if status == 200 else {'raw': body.decode(errors='replace')[:300]}
    _out({'case': 'page-summary', 'http': status, 'elapsed': round(time.time() - started, 3),
          'connection': value.get('connection'), 'at': started})


RETRY_GENERIC = ('AVA could not confirm the optional service started. Select Refresh bot status. '
                 'If it stays offline, ask the host operator to check the ava_bot service before retrying.')


def page_retry():
    """The AVA Bot page's Retry: POST /api/chat/bot/retry with {} (AvaBotPage.tsx retryPackage).

    Also reports whether the page offers Retry at that moment (its canRetry predicate over
    /api/ava-bot/summary and /api/chat/bot) and the text its catch branch renders.
    """
    auth = _session()
    _, raw = _call('/api/ava-bot/summary', headers=auth)
    summary = json.loads(raw)
    _, raw = _call('/api/chat/bot', headers=auth)
    bot = json.loads(raw)
    c, agent = summary.get('connection') or {}, summary.get('agent') or None
    online = c.get('status') == 'online'
    needs = bool(agent) and agent.get('lane') != 'off' and agent.get('status') not in ('installing', 'online', 'unavailable') \
        and agent.get('install_error') != 'disabled'
    can_retry = (agent or {}).get('lane') != 'off' and not c.get('data_kept') and (
        c.get('install_error') == 'failed' or bot.get('channel_state') == 'offline' or (online and needs))
    started = time.time()
    status, raw = _call('/api/chat/bot/retry', b'{}', {**auth, 'Content-Type': 'application/json'})
    try:
        detail = json.loads(raw).get('detail')
    except ValueError:
        detail = raw.decode(errors='replace')[:300]
    # AvaBotPage.tsx retryPackage(): catch renders detail for 409 and 503, else the fixed generic text.
    rendered = (detail if status in (409, 503) and detail else RETRY_GENERIC) if status >= 400 else 'success'
    _out({'case': 'page-retry', 'http': status, 'detail': detail, 'elapsed': round(time.time() - started, 3),
          'channel_state': bot.get('channel_state'), 'connection': c, 'agent': agent, 'page_offers_retry': can_retry,
          'page_text_after_retry': rendered, 'page_pause_visible': bool(c.get('clock') or c.get('signing')), 'at': started,
          # Exact bodies the page received, for replay into the rendered component.
          'raw': {'summary': summary, 'bot': bot, 'retry': {'status': status, 'body': raw.decode(errors='replace')[:2000]}}})


def unlink(room):
    """Remove one Telegram room's chat link through the product store."""
    from services.chat_links import remove_link
    with AccountStore()._connect() as db:
        row = db.execute("SELECT id FROM chat_links WHERE channel='telegram' AND external_id=?", (str(room),)).fetchone()
    removed = bool(row) and remove_link(row[0])
    _out({'case': 'unlink', 'room': int(room), 'removed': bool(removed)})


def slack_link(user, room):
    """Link one more synthetic Slack user through the real onboarding path (code sent as a DM), then warm it up."""
    from services import chat_links

    def dm(text):
        stamp = str(S._ids.next())
        S.peers({'slack': {'type': 'events_api', 'envelope_id': 'synthetic-' + stamp,
            'payload': {'type': 'event_callback', 'team_id': 'TSYNTH', 'api_app_id': 'ASYNTH',
                'event_id': 'Ev' + stamp, 'event_time': int(time.time()),
                'authorizations': [{'is_bot': True, 'is_enterprise_install': False, 'user_id': 'USYNTHBOT', 'team_id': 'TSYNTH'}],
                'event': {'type': 'message', 'channel_type': 'im', 'channel': room, 'user': user,
                    'ts': f'{int(time.time())}.{int(stamp) % 1000000:06d}', 'text': text}}}})
    if not chat_links.resolve_account('slack', user):
        store = AccountStore()
        account = store.get_by_username('synthetic-slack-' + user.lower())
        if account is None:
            account = store.create('synthetic-slack-' + user.lower(), secrets.token_urlsafe(24), 'admin')
        dm(chat_links.issue(account.id, 'slack')['code'])
        S.wait(lambda: chat_links.resolve_account('slack', user))
    for attempt in range(3):
        start = len(S.peers()['messages'])
        dm('Synthetic Slack warmup ' + user)
        delivered = S.wait(lambda: next((m for m in S.peers()['messages'][start:] if m['channel'] == 'slack'
                                         and m['body'].get('channel') == room), None))
        if 'Synthetic offline answer.' in json.dumps(delivered['body']):
            break
    else:
        raise AssertionError('linked Slack user never answered')
    _out({'case': 'slack-link', 'user': user, 'room': room, 'linked': True, 'attempts': attempt + 1})


def call_setup(number):
    """Configure an eligible outbound agent, calling hours and the call.place action."""
    from agents_store import AgentsStore
    from services import chat_action_settings, oneshot_controls
    from services.principal import Principal
    store = AccountStore()
    operator = S.link()
    account = store.get(operator)
    if 'outbound.call' not in account.capabilities:
        store.update(account.id, extra_capabilities=('outbound.call',))
        account = store.get(operator)
    actor = Principal('user', account.id, account.username, account.capabilities, True)
    with AgentsStore() as agents:
        if not agents.get_by_slug('synthetic_outbound'):
            agents.create(display_name='Synthetic Outbound', slug='synthetic_outbound', provider='local',
                          prompt='Synthetic offline outbound qualification.', greeting='Synthetic outbound hello.')
        row = agents.get_by_slug('synthetic_outbound')
    import sqlite3
    import os
    tools = ['blind_transfer', 'check_extension_status', 'microsoft_calendar', 'hangup_call']
    scope = {'transfer': {'destination_policy': 'selected', 'destination_keys': ['synthetic_desk']},
             'microsoft_calendar': {'account_policy': 'selected', 'account_keys': ['synthetic_calendar']}}
    with sqlite3.connect(os.environ['AGENTS_DB_PATH']) as db:
        columns = {r[1] for r in db.execute('PRAGMA table_info(agents)')}
        updates = {'tools_json': json.dumps(tools), 'tool_configs_json': json.dumps(scope), 'is_active': 1}
        if 'is_default' in columns:
            updates['is_default'] = 0
        if 'email_enabled' in columns:
            updates['email_enabled'] = 0
        db.execute('UPDATE agents SET ' + ','.join(k + '=?' for k in updates) + ' WHERE slug=?',
                   (*updates.values(), 'synthetic_outbound'))
    view = oneshot_controls.view()
    values = {key: view['settings'][key] for key in oneshot_controls.SETTING_FIELDS} if 'settings' in view else None
    if values is None:
        raise AssertionError('calling settings view shape: ' + ','.join(view))
    values.update({'timezone': 'UTC', 'window_start': '00:00', 'window_end': '23:59', 'outbound_agent_slug': 'synthetic_outbound'})
    caps = {}
    oneshot_controls.configure(values, caps, expected=view['settings']['version'], actor=actor)
    row = next(r for r in chat_action_settings.read()['actions'] if r['name'] == 'call.place')
    if not row.get('enabled'):
        chat_action_settings.configure_action('call.place', True, expected=row['version'], actor=actor)
    _out({'case': 'call-setup', 'agent': 'synthetic_outbound', 'number': number,
          'settings': oneshot_controls.view()['settings']})


def call_request(room, label, number):
    """Ask for one call draft in a Telegram room through the deterministic call grammar; keep its card."""
    room = int(room)
    before = len(S.peers()['messages'])
    started = time.time()
    S.send('Call +' + number + ' and tell them: synthetic qualification message', room)
    keyboard = lambda m: (m['channel'] == 'telegram' and m['body'].get('chat_id') == str(room)
                          and any(b['text'] == 'Approve and call' for r in (m['body'].get('reply_markup') or {}).get('inline_keyboard', []) for b in r))
    found = S.wait(lambda: next((m for m in S.peers()['messages'][before:] if keyboard(m)), None), timeout=40)
    (STATE / ('k2-' + label + '.json')).write_text(json.dumps({'room': room, 'card': found, 'at': started}))
    _out({'case': 'call-card', 'label': label, 'card_text': found['body'].get('text'), 'elapsed': found['at'] - started})


def call_state():
    """Core and one-shot job truth for every call.place draft (no message content)."""
    from src.core import oneshot_jobs as jobs
    with AccountStore()._connect() as db:
        intents = [dict(r) for r in db.execute("SELECT id,state,result,notice,lease,payload,created,updated,deadline FROM chat_action_intents WHERE name='call.place' ORDER BY created")]
        cards = [dict(r) for r in db.execute("SELECT c.receipt,c.item,c.action,c.used,c.expires FROM chat_decision_cards c JOIN chat_action_intents i ON i.id=c.item WHERE i.name='call.place'")]
        approvals = [dict(r) for r in db.execute('SELECT * FROM chat_call_approvals')] if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='chat_call_approvals'").fetchone() else []
    found = []
    for intent in intents:
        try:
            ident = json.loads(intent.pop('payload'))['_review_inputs']['job_id']
        except (ValueError, KeyError, TypeError):
            continue
        job = jobs.get(ident)
        if job:
            found.append({k: job.get(k) for k in ('job_id', 'version', 'state', 'claimed', 'attempt_id', 'expires')})
    _out({'case': 'call-state', 'intents': intents, 'cards': cards, 'approvals': approvals, 'jobs': found})


def retention(table, count):
    """Fill a capped metadata table with synthetic obsolete rows (no live card, intent or turn)."""
    count = int(count)
    with AccountStore().transaction() as db:
        columns = [r[1] for r in db.execute('PRAGMA table_info(' + table + ')')]
        have = db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
        rows = []
        for n in range(max(0, count - have)):
            value = {}
            for c in columns:
                if c in ('item', 'receipt', 'turn_id'):
                    value[c] = 'synthetic-obsolete-%05d' % n if c != 'receipt' else 'synthetic-obsolete-receipt-%05d' % n
                elif c == 'scope':
                    value[c] = '0' * 63 + '1'
                elif c == 'channel':
                    value[c] = 'telegram'
                elif c == 'generation':
                    value[c] = 1
                elif c == 'binding':
                    value[c] = 'f' * 64
                elif c == 'boot_id':
                    value[c] = '%032x' % (n + 1)
                else:
                    value[c] = None
            rows.append(tuple(value[c] for c in columns))
        db.executemany('INSERT INTO ' + table + ' VALUES(' + ','.join('?' * len(columns)) + ')', rows)
        total = db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
    _out({'case': 'retention-fill', 'table': table, 'columns': columns, 'inserted': len(rows), 'total': total})


def retention_state(table):
    with AccountStore()._connect() as db:
        total = db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
        synthetic = db.execute("SELECT count(*), min(rowid), max(rowid) FROM " + table + " WHERE " +
                               ("item" if table != 'chat_retired_boots' else "binding") + " LIKE " +
                               ("'synthetic-obsolete-%'" if table != 'chat_retired_boots' else "'ffff%'")).fetchone()
        real = [dict(r) for r in db.execute('SELECT rowid,* FROM ' + table + ' WHERE ' +
                ("item NOT LIKE 'synthetic-obsolete-%'" if table != 'chat_retired_boots' else "binding NOT LIKE 'ffff%'") + ' ORDER BY rowid')]
    _out({'case': 'retention-state', 'table': table, 'total': total, 'synthetic': list(synthetic), 'real': real})


if __name__ == '__main__':
    globals()[sys.argv[1]](*sys.argv[2:])

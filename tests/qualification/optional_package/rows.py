"""Composed and image recovery rows on an owned disposable rig. Synthetic data only.

Each row writes ``row-<name>.json`` with ``result`` pass/fail and ``layer``; a row that
cannot reach its pass condition records ``fail`` with the observation, never a retry.
"""
import argparse
import json
from pathlib import Path
import time
import traceback

from run import Rig

ANSWER = 'Synthetic offline answer.'
LAPSED = 'Your AVA Bot license has lapsed. Ask your administrator to extend it in AVA Bot settings.'
TIMED_OUT = "I couldn't finish this in time, and nothing changed. Send it again to retry."
DAY = 86_400
# Core's harness freshness predicate (agent_routing.available without the per-process engine cache).
AVAILABLE = ('import json,time;from services import agent_store;r=agent_store.read("SELECT health,last_seen_at,api_version FROM agent_install WHERE id=1")[0];'
             'print(json.dumps(r["health"]=="bootstrapped" and r["api_version"]==1 and r["last_seen_at"] is not None and time.time()-r["last_seen_at"]<=30))')


def scenario(rig, label, name, *args):
    output = rig.compose('exec', '-T', 'admin_ui', 'python', '/fixture/scenario.py', name, *args)
    rows = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
    rig.record('scenario-' + label, rows)
    return rows[-1] if rows else None


def ask(rig, label, room, text, expect=ANSWER, timeout=70):
    return scenario(rig, label, 'ask', str(room), text, expect, str(timeout))


def control(rig, **values):
    return scenario(rig, 'control-' + str(int(time.time() * 1000)), 'control', json.dumps(values))


def peer_state(rig):
    return json.loads(rig.exec('peers', "import json,urllib.request;print(json.dumps(json.load(urllib.request.urlopen('http://127.0.0.1:9090/fixture/state'))))"))


def peer_post(rig, body):
    code = ("import json,urllib.request;urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:9090/fixture/state',"
            "data=" + repr(json.dumps(body)) + ".encode(),headers={'Content-Type':'application/json'}),timeout=5).read()")
    rig.exec('peers', code)


def telegram(rig, room, text):
    stamp = time.time_ns() // 1000
    peer_post(rig, {'telegram': {'update_id': stamp, 'message': {'message_id': stamp, 'date': int(time.time()),
        'chat': {'id': room, 'type': 'private'}, 'from': {'id': room, 'is_bot': False, 'language_code': 'en'}, 'text': text}}})


def texts(rig, room, since):
    return [m for m in peer_state(rig)['messages'] if m['channel'] == 'telegram'
            and m['body'].get('chat_id') == str(room) and m['at'] >= since]


def container(rig, service):
    ident = rig.compose('ps', '-a', '-q', service)
    data = json.loads(rig.docker('inspect', ident))[0]
    state = data['State']
    return {'id': data['Id'], 'started_at': state['StartedAt'], 'restarts': data['RestartCount'],
            'status': state['Status'], 'health': (state.get('Health') or {}).get('Status'),
            'oom_killed': state.get('OOMKilled'), 'exit_code': state.get('ExitCode')}


def core_health(rig):
    return rig.exec('admin_ui', "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:3003/health').status)") == '200'


def bot_status(rig):
    return json.loads(rig.exec('ava_bot', "print(open('/tmp/ava-bot-status.json').read())"))


def one(rig, sql):
    rows = rig.query(sql)
    return rows[0] if rows else None


def links(rig):
    return rig.query('SELECT id,channel,external_id,account_id FROM chat_links ORDER BY id')


def a4(rig):
    """Core unreachable 30 s, idle and with an inbound message; package never restarted."""
    ask(rig, 'a4-warm', 10001, 'A4 warmup')
    bot = container(rig, 'ava_bot')
    cases = []
    for inbound in (False, True):
        rig.compose('stop', '-t', '10', 'admin_ui')
        down = time.time()
        if inbound:
            telegram(rig, 10001, 'A4 message during the Core outage')
        time.sleep(30)
        rig.compose('start', 'admin_ui')
        up = time.time()
        rig.wait(lambda: core_health(rig), timeout=60)
        seen = rig.wait(lambda: (lambda r: r if r['last_seen_at'] > up and json.loads(r['health'])['state'] == 'ready' else None)(
            one(rig, 'SELECT last_seen_at,health FROM bot_install')), timeout=90)
        agent = rig.wait(lambda: (lambda r: r if r['last_seen_at'] > up else None)(one(rig, 'SELECT last_seen_at,health,generation FROM agent_install')), timeout=60)
        time.sleep(20)
        after = texts(rig, 10001, down)
        reply = ask(rig, 'a4-after-' + ('inbound' if inbound else 'idle'), 10001, 'A4 after outage')
        cases.append({'inbound_during_outage': inbound, 'outage_seconds': up - down,
                      'bot_seen_after_core_up_s': seen['last_seen_at'] - up, 'bot_health': json.loads(seen['health'])['state'],
                      'harness_seen_after_core_up_s': agent['last_seen_at'] - up, 'harness_health': agent['health'],
                      'messages_in_room_since_outage': [m['body'].get('text') for m in after], 'next_answer': reply['reply']['body']['text']})
    rig.wait(lambda: container(rig, 'ava_bot')['health'] == 'healthy', timeout=120)
    now = container(rig, 'ava_bot')
    ok = (now['id'] == bot['id'] and now['started_at'] == bot['started_at'] and now['restarts'] == bot['restarts']
          and all(c['bot_health'] == 'ready' and c['harness_health'] == 'bootstrapped' and c['next_answer'] == ANSWER for c in cases))
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'cases': cases, 'package_before': bot, 'package_after': now}


def c3(rig):
    """Restart Core, then the package; links intact and the next message is answered."""
    before = links(rig)
    steps = []
    for service in ('admin_ui', 'ava_bot'):
        generation = one(rig, 'SELECT generation FROM agent_install')['generation']
        start = time.time()
        rig.compose('restart', '-t', '20', service)
        rig.wait(lambda: core_health(rig), timeout=60)
        if service == 'ava_bot':
            rig.wait(lambda: one(rig, 'SELECT generation,health FROM agent_install')['generation'] > generation, timeout=90)
        reply = ask(rig, 'c3-after-' + service, 10001, 'C3 after restart of ' + service, timeout=90)
        steps.append({'restarted': service, 'links_equal': links(rig) == before, 'answer': reply['reply']['body']['text'],
                      'answered_after_s': reply['reply']['at'] - start, 'agent_lane': reply['agent_lane'],
                      'generation_before': generation, 'generation_after': one(rig, 'SELECT generation FROM agent_install')['generation']})
    ok = all(s['links_equal'] and s['answer'] == ANSWER for s in steps)
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'links': len(before), 'steps': steps}


def c5(rig):
    """Trial -> grace -> lapsed -> trial through the existing first-connection rule."""
    original = one(rig, 'SELECT first_connected_at FROM bot_install')['first_connected_at']
    now = int(time.time())
    phases = []

    def set_first(value):
        rig.exec('admin_ui', 'from services.accounts import AccountStore;d=AccountStore()._connect();'
                 'd.execute("UPDATE bot_install SET first_connected_at=? WHERE id=1",(' + str(int(value)) + ',));d.commit()')

    def wait_state(state):
        return rig.wait(lambda: (lambda h: h if h.get('license_state') == state else None)(
            json.loads(one(rig, 'SELECT health FROM bot_install')['health'])), timeout=60)

    def core_entitlement():
        return json.loads(rig.exec('admin_ui', 'import json;from services.entitlement import entitlement;print(json.dumps(entitlement()))'))

    try:
        for label, first, state, expect in (('grace', now - 33 * DAY, 'grace', ANSWER), ('lapsed', now - 40 * DAY, 'lapsed', LAPSED)):
            set_first(first)
            health = wait_state(state)
            reply = ask(rig, 'c5-' + label, 10001, 'C5 message during ' + label, expect=expect)
            phases.append({'phase': label, 'bot_health': health, 'core': core_entitlement(),
                           'reply': reply['reply']['body']['text'], 'agent_lane': reply['agent_lane']})
        # A Core result due while lapsed is retained, not delivered, then delivered once after relicence.
        set_first(original)
        wait_state('trial')
        prepared = scenario(rig, 'c5-result-prepare', 'combined_result_prepare')
        rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-pause-delivery').touch()")
        scenario(rig, 'c5-result-due', 'combined_result_confirm')
        result = json.loads(rig.exec('admin_ui', "print(open('/app/project/combined-result.synthetic.json').read())"))
        set_first(now - 40 * DAY)
        wait_state('lapsed')
        rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-pause-delivery').unlink()")
        held_since = time.time()
        time.sleep(35)
        held = [m for m in texts(rig, result['room'], held_since) if m['body'].get('text') == result['outbox']['text']]
        row = one(rig, "SELECT delivery FROM agent_replies WHERE turn_id='" + result['outbox']['turn_id'] + "' AND reply_seq=" + str(result['outbox']['reply_seq']))
        set_first(original)
        wait_state('trial')
        delivered = rig.wait(lambda: [m for m in texts(rig, result['room'], held_since) if m['body'].get('text') == result['outbox']['text']], timeout=60)
        time.sleep(20)
        delivered = [m for m in texts(rig, result['room'], held_since) if m['body'].get('text') == result['outbox']['text']]
        phases.append({'phase': 'result-while-lapsed', 'delivered_while_lapsed': len(held), 'row_while_lapsed': row,
                       'delivered_after_relicence': len(delivered), 'prepared': prepared is not None})
        trial = ask(rig, 'c5-trial', 10001, 'C5 message after relicence')
        phases.append({'phase': 'trial', 'reply': trial['reply']['body']['text'], 'core': core_entitlement()})
    finally:
        set_first(original)
    grace, lapsed, held, trial = phases
    ok = (grace['reply'] == ANSWER and grace['core']['state'] == 'grace'
          and lapsed['reply'] == LAPSED and lapsed['core']['state'] == 'expired' and not lapsed['agent_lane']
          and held['delivered_while_lapsed'] == 0 and held['row_while_lapsed'] and held['row_while_lapsed']['delivery'] == 'due'
          and held['delivered_after_relicence'] == 1 and trial['reply'] == ANSWER)
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'phases': phases,
            'note': 'first_connected_at moved in Core state to enter grace/lapsed; voice has no path in this rig'}


def d3(rig):
    """Contained crash, then a permanently unavailable harness with a turn in flight."""
    bot = container(rig, 'ava_bot')
    generation = one(rig, 'SELECT generation FROM agent_install')['generation']
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-crash-harness').touch()")
    rig.wait(lambda: one(rig, 'SELECT generation FROM agent_install')['generation'] > generation, timeout=120)
    crash_status = bot_status(rig)
    after_crash = ask(rig, 'd3-after-crash', 10001, 'D3 after contained crash', timeout=90)
    # Permanent: a turn in flight, then the harness never starts again.
    lost_room = 10161
    control(rig, mode='answer', completion_delay=0)
    ask(rig, 'd3-link', lost_room, 'D3 warmup', timeout=120)
    control(rig, mode='answer', completion_delay=40)
    turns = lambda: rig.query("SELECT turn_id,state FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id='" + str(lost_room) + "') ORDER BY admitted_at")
    count = len(turns())
    sent = time.time()
    telegram(rig, lost_room, 'D3 turn lost with the harness')
    rig.wait(lambda: len(turns()) > count and turns()[-1]['state'] in ('accepted', 'running'), timeout=30)
    lost = turns()[-1]
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-dead-harness').touch();Path('/tmp/qualification-crash-harness').touch()")
    died = time.time()
    control(rig, completion_delay=0)
    rig.wait(lambda: not json.loads(rig.exec('admin_ui', AVAILABLE)), timeout=90)
    unavailable_after = time.time() - died
    fallback = ask(rig, 'd3-fallback', 10001, 'D3 message while harness is down', timeout=60)
    dead_status = bot_status(rig)
    told = rig.wait(lambda: [m for m in texts(rig, lost_room, sent) if m['body'].get('text') == TIMED_OUT], timeout=300)
    time.sleep(30)
    told = [m for m in texts(rig, lost_room, sent) if m['body'].get('text') == TIMED_OUT]
    lost_after = next(t for t in turns() if t['turn_id'] == lost['turn_id'])
    now = container(rig, 'ava_bot')
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-dead-harness').unlink()")
    removed = time.time()
    try:
        recovered = rig.wait(lambda: one(rig, 'SELECT generation,health FROM agent_install')['health'] == 'bootstrapped'
                             and json.loads(rig.exec('admin_ui', AVAILABLE)), timeout=300)
    except AssertionError:
        recovered = False
    recovery = {'seconds': time.time() - removed, 'agent_install': one(rig, 'SELECT generation,health,last_seen_at FROM agent_install'),
                'available': json.loads(rig.exec('admin_ui', AVAILABLE)), 'status': bot_status(rig)}
    lost_texts = [m['body'].get('text') for m in texts(rig, lost_room, sent)]
    ok = (crash_status['harness']['restarts'] >= 1 and after_crash['reply']['body']['text'] == ANSWER
          and not fallback['agent_lane'] and fallback['reply']['body']['text'] == ANSWER
          and dead_status['channels']['state'] == 'running' and dead_status['harness']['state'] in ('backoff', 'running')
          and len(told) == 1 and lost_after['state'] not in ('accepted', 'running')
          and now['id'] == bot['id'] and now['started_at'] == bot['started_at'] and bool(recovered))
    return {'result': 'pass' if ok else 'fail', 'layer': 'image', 'crash_status': crash_status,
            'after_crash': after_crash['reply']['body']['text'], 'unavailable_after_s': unavailable_after,
            'fallback': fallback, 'dead_status': dead_status, 'timed_out_notices': len(told), 'lost_turn': lost_after,
            'lost_room_texts': lost_texts, 'package_before': bot, 'package_after': now, 'recovery': recovery}


def d1(rig):
    """Model hangs 120 s: delivery polling and Core-bound taps continue; the turn ends with existing wording."""
    room_card, room_hang = 10171, 10172
    control(rig, mode='answer', completion_delay=0)
    ask(rig, 'd1-link-hang', room_hang, 'D1 warmup', timeout=120)
    prepared = scenario(rig, 'd1-card', 'combined_result_prepare')
    state = json.loads(rig.exec('admin_ui', "print(open('/app/project/combined-result.synthetic.json').read())"))
    control(rig, mode='answer', completion_delay=120)
    sent = time.time()
    telegram(rig, room_hang, 'D1 turn with a hung model')
    time.sleep(10)
    seen_before = one(rig, 'SELECT last_seen_at FROM bot_install')['last_seen_at']
    tapped = time.time()
    rig.exec('admin_ui', 'import sys;sys.argv=["x"];sys.path.insert(0,"/fixture");import json,scenario;'
             's=json.load(open("/app/project/combined-result.synthetic.json"));scenario.confirm(s["card"],s["room"])')
    executed = rig.wait(lambda: (lambda r: r if r and r['state'] == 'done' else None)(
        one(rig, "SELECT id,state,updated FROM chat_action_intents WHERE room='" + str(state['room']) + "' ORDER BY created DESC LIMIT 1")), timeout=60)
    executed_after = time.time() - tapped
    time.sleep(20)
    seen_during = one(rig, 'SELECT last_seen_at FROM bot_install')['last_seen_at']
    ending = rig.wait(lambda: [m for m in texts(rig, room_hang, sent) if m['body'].get('text') not in (
        "I'm still working on this; the answer will land here.",)], timeout=260)
    control(rig, completion_delay=0)
    hang_texts = [m['body'].get('text') for m in texts(rig, room_hang, sent)]
    timeout_words = (TIMED_OUT, "I ran out of time on this one. Say continue and I'll pick up from here.")
    ended = next((t for t in hang_texts if t in timeout_words), None)
    ok = executed is not None and seen_during > seen_before and ended is not None
    return {'result': 'pass' if ok else 'fail', 'layer': 'image', 'card_executed_during_hang_s': executed_after,
            'delivery_poll_advanced_during_hang': seen_during - seen_before, 'hang_room_texts': hang_texts,
            'ending_wording': ended, 'first_non_notice': ending[0]['body'].get('text'), 'prepared': prepared is not None,
            'not_exercised': 'live call cards (the rig has no call source)'}


def d5(rig):
    """SIGTERM with a native delivery in flight and a running turn."""
    room_turn = 10181
    control(rig, mode='answer', completion_delay=0, send_delay=0)
    ask(rig, 'd5-link', room_turn, 'D5 warmup', timeout=120)
    scenario(rig, 'd5-result-prepare', 'combined_result_prepare')
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-pause-delivery').touch()")
    scenario(rig, 'd5-result-due', 'combined_result_confirm')
    result = json.loads(rig.exec('admin_ui', "print(open('/app/project/combined-result.synthetic.json').read())"))
    control(rig, mode='answer', completion_delay=40, send_delay=6)
    sent = time.time()
    telegram(rig, room_turn, 'D5 turn running at shutdown')
    rig.wait(lambda: rig.query("SELECT state FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id='" + str(room_turn) + "') ORDER BY admitted_at DESC LIMIT 1")[0]['state'] == 'running', timeout=30)
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-pause-delivery').unlink()")
    time.sleep(3)  # the result's native send is now inside the 6 s synthetic latency
    stop_start = time.time()
    rig.compose('stop', '-t', '60', 'ava_bot')
    stop_seconds = time.time() - stop_start
    stopped = container(rig, 'ava_bot')
    row_at_stop = one(rig, "SELECT delivery FROM agent_replies WHERE turn_id='" + result['outbox']['turn_id'] + "' AND reply_seq=" + str(result['outbox']['reply_seq']))
    logs = rig.compose('logs', '--no-color', '--tail', '80', 'ava_bot')
    control(rig, completion_delay=0, send_delay=0)
    rig.compose('start', 'ava_bot')
    rig.wait(lambda: one(rig, 'SELECT health FROM agent_install')['health'] == 'bootstrapped', timeout=90)
    time.sleep(60)
    delivered = [m for m in texts(rig, result['room'], sent) if m['body'].get('text') == result['outbox']['text']]
    turn_answers = [m for m in texts(rig, room_turn, sent) if m['body'].get('text') == ANSWER]
    turn_row = rig.query("SELECT t.turn_id,t.state,r.delivery,r.kind FROM agent_turns t LEFT JOIN agent_replies r ON r.turn_id=t.turn_id "
                         "WHERE t.sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id='" + str(room_turn) + "') AND t.admitted_at>=" + str(sent - 1))
    ok = (stopped['exit_code'] == 0 and stop_seconds < 60 and len(delivered) == 1
          and row_at_stop and row_at_stop['delivery'] in ('sent', 'uncertain') and len(turn_answers) == 1)
    return {'result': 'pass' if ok else 'fail', 'layer': 'image', 'stop_seconds': stop_seconds, 'stopped': stopped,
            'reply_row_at_stop': row_at_stop, 'result_deliveries': len(delivered), 'turn_rows': turn_row,
            'turn_room_texts': [(round(m['at'] - stop_start, 1), m['body'].get('text')) for m in texts(rig, room_turn, sent)], 'turn_answers_after_restart': len(turn_answers),
            'shutdown_log_tail': logs.splitlines()[-30:]}


def d6(rig):
    """Cross the 768m limit inside the production process; restart policy returns it with state intact."""
    before = container(rig, 'ava_bot')
    binding = one(rig, 'SELECT install_id,first_connected_at FROM bot_install')
    link_rows = links(rig)
    generation = one(rig, 'SELECT generation FROM agent_install')['generation']
    turns = rig.query('SELECT count(*) AS n FROM agent_turns')[0]['n']
    harness = json.loads(rig.exec('ava_bot', "import json,os;print(json.dumps(sorted(os.listdir('/var/lib/ava-bot/harness'))))"))
    since = str(int(time.time()) - 1)
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-memory-fault').touch()")
    restarted = rig.wait(lambda: (lambda c: c if c['restarts'] > before['restarts'] and c['status'] == 'running' else None)(container(rig, 'ava_bot')), timeout=180)
    rig.wait(lambda: one(rig, 'SELECT generation,health FROM agent_install')['generation'] > generation, timeout=120)
    back = time.time()
    rig.wait(lambda: (lambda r: r['last_seen_at'] > back and json.loads(r['health'])['state'] == 'ready')(
        one(rig, 'SELECT last_seen_at,health FROM bot_install')), timeout=120)
    reply = ask(rig, 'd6-after', 10001, 'D6 after memory restart', timeout=90)
    events = rig.docker('events', '--since', since, '--until', str(int(time.time())), '--filter',
                        'container=' + before['id'], '--format', '{{.Action}}')
    after_harness = json.loads(rig.exec('ava_bot', "import json,os;print(json.dumps(sorted(os.listdir('/var/lib/ava-bot/harness'))))"))
    ok = (restarted['id'] == before['id'] and 'oom' in events.split() and binding == one(rig, 'SELECT install_id,first_connected_at FROM bot_install')
          and links(rig) == link_rows and rig.query('SELECT count(*) AS n FROM agent_turns')[0]['n'] >= turns
          and set(harness) <= set(after_harness) and reply['reply']['body']['text'] == ANSWER)
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'before': before, 'after': restarted,
            'docker_events': events.split(), 'binding_unchanged': True, 'answer': reply['reply']['body']['text'],
            'note': 'the in-flight task at the kill is not recoverable by design; documented in the runbook'}


def i3(rig, boundaries=None, upgraded=None):
    """A failed optional refresh leaves the previous package serving and records Retry."""
    import optional_install
    summary_code = ('import json;from services import bot_control;s=bot_control.summary();'
                    'print(json.dumps({"connection":s["connection"],"agent":s["agent"]}))')

    def boom(*args, **kwargs):
        raise RuntimeError('optional command failed: synthetic qualification fault')

    def once(cls, name):
        original = getattr(cls, name)
        state = {'calls': 0}

        def patched(self, *args, **kwargs):
            state['calls'] += 1
            if state['calls'] == 1:
                raise RuntimeError('optional command failed: synthetic qualification fault')
            return original(self, *args, **kwargs)
        return original, patched

    cases = []
    matrix = (('build', optional_install.Runtime, 'build'),
              ('before-recreation', optional_install.Runtime, 'start'),
              ('after-recreation', optional_install.Installer, 'wait_ready'))
    for label, cls, name in [m for m in matrix if boundaries is None or m[0] in boundaries]:
        before = container(rig, 'ava_bot')
        original, patched = once(cls, name)
        setattr(cls, name, patched)
        try:
            rig.install(enable_harness=True)
            outcome, output = 0, 'AVA Bot started.'
        except Exception as exc:
            outcome, output = 1, type(exc).__name__ + ': ' + str(exc)
        finally:
            setattr(cls, name, original)
        rig.compose('exec', '-T', '--user', '1000:1000', 'admin_ui', 'python3', '-c',
                    'import sys;from services import optional_install_record as r;r.record("bot",' + str(outcome) + ',' + repr(output) + ')')
        rig.wait(lambda: core_health(rig), timeout=60)
        serving = rig.wait(lambda: (lambda c: c if c['status'] == 'running' else None)(container(rig, 'ava_bot')), timeout=120)
        rig.wait(lambda: one(rig, 'SELECT health FROM agent_install')['health'] == 'bootstrapped', timeout=120)
        reply = ask(rig, 'i3-' + label, 10001, 'I3 after failed refresh at ' + label, timeout=120)
        summary = json.loads(rig.exec('admin_ui', summary_code))
        agent = summary['agent'] or {}
        connection = summary['connection']
        # The AVA Bot page's Retry rule (AvaBotPage canRetry and agentNeedsRetry), evaluated on Core's summary.
        needs = (bool(agent) and agent.get('lane') != 'off' and agent.get('status') not in ('installing', 'online', 'unavailable')
                 and agent.get('install_error') != 'disabled')
        online = connection['status'] == 'online'
        retry_shown = (agent.get('lane') != 'off' and not connection.get('data_kept')
                       and (connection.get('install_error') == 'failed' or connection['status'] == 'offline' or (online and needs)))
        journal = rig.query('SELECT id,kind,direction,epoch,state,authoritative FROM optional_migrations ORDER BY id')
        cases.append({'boundary': label, 'installer_exit': outcome, 'installer_error': output,
                      'package_recreated': serving['id'] != before['id'] or serving['started_at'] != before['started_at'],
                      'answer': reply['reply']['body']['text'], 'connection': connection, 'agent': agent,
                      'retry_button_rule': retry_shown, 'journal_tail': journal[-2:]})
    # Successful retry clears the recorded failure.
    rig.install(enable_harness=True)
    rig.compose('exec', '-T', '--user', '1000:1000', 'admin_ui', 'python3', '-c',
                'from services import optional_install_record as r;r.record("bot",0,"AVA Bot started.")')
    cleared = json.loads(rig.exec('admin_ui', summary_code))['connection']['install_error']
    serving_ok = all(c['installer_exit'] == 1 and c['answer'] == ANSWER and c['connection']['install_error'] == 'failed' for c in cases)
    retry_ok = all(c['retry_button_rule'] for c in cases)
    if upgraded is not None:
        ok = serving_ok and retry_ok and cleared is None and upgraded['core_healthy_after_replacement']
        return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'core_image_replacement': upgraded, 'cases': cases,
                'previous_package_served_every_boundary': serving_ok, 'retry_shown_every_boundary': retry_ok,
                'cleared_after_successful_retry': cleared is None}
    # The Core upgrade half is not exercised here, so a clean run stays not_run, never pass.
    return {'result': 'not_run' if serving_ok and retry_ok and cleared is None else 'fail', 'layer': 'compose',
            'cases': cases, 'previous_package_served_every_boundary': serving_ok,
            'retry_shown_every_boundary': retry_ok, 'cleared_after_successful_retry': cleared is None,
            'not_exercised': 'the Core image upgrade itself (Core is unchanged in the rig; its updater is outside this rig)'}


def a5(rig):
    """Typing after a finished turn and after a turn lost with its harness (composed probe)."""
    room = 10201
    control(rig, mode='answer', completion_delay=0)
    ask(rig, 'a5-link', room, 'A5 warmup', timeout=120)
    typing = lambda since: [a['at'] for a in peer_state(rig)['actions'] if a['chat_id'] == str(room) and a['at'] >= since]
    control(rig, completion_delay=8)
    sent = time.time()
    telegram(rig, room, 'A5 finished turn')
    final = rig.wait(lambda: [m for m in texts(rig, room, sent) if m['body'].get('text') == ANSWER], timeout=90)[0]
    time.sleep(20)
    during = typing(sent)
    after_final = [t - final['at'] for t in during if t > final['at']]
    control(rig, completion_delay=60)
    sent = time.time()
    telegram(rig, room, 'A5 turn lost with the harness')
    rig.wait(lambda: rig.query("SELECT state FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='telegram' AND external_id='"
                               + str(room) + "') ORDER BY admitted_at DESC LIMIT 1")[0]['state'] == 'running', timeout=30)
    time.sleep(5)
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-dead-harness').touch();Path('/tmp/qualification-crash-harness').touch()")
    died = time.time()
    control(rig, completion_delay=0)
    told = rig.wait(lambda: [m for m in texts(rig, room, sent) if m['body'].get('text') == TIMED_OUT], timeout=300)[0]
    lost_typing = [t - died for t in typing(died)]
    rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-dead-harness').unlink()")
    removed = time.time()
    try:
        rig.wait(lambda: json.loads(rig.exec('admin_ui', AVAILABLE)), timeout=300)
        recovered_after = time.time() - removed
    except AssertionError:
        recovered_after = None
    ok = (bool(during) and all(t <= 10 for t in after_final) and all(t <= 10 for t in lost_typing))
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'finished_turn_typing_count': len(during),
            'typing_after_final_s': after_final, 'lost_turn_typing_after_harness_death_s': [round(t, 1) for t in lost_typing],
            'core_timed_out_notice_after_death_s': told['at'] - died, 'harness_available_again_after_s': recovered_after,
            'note': 'probe for the unit row A5; typing follows Core\'s working list'}


def f4(rig):
    """Physical restore of every store as one set (account import is a separate, unexercised path)."""
    names = [n for n in ('admin_state', 'bot_private', 'bot_public', 'agent_public', 'agent_trust',
                         'engine_trust', 'phone_trust', 'project') if n in rig.config['volumes']]
    for name in names:
        rig.config['volumes'][name + '_physical_copy'] = {'name': rig.project + '_' + name + '_physical_copy'}
    rig.save_config()
    image = rig.config['services']['ava_bot']['image']

    def copy(pairs):
        args = ['run', '--rm', '--network', 'none', '--label', 'com.ava.qualification.project=' + rig.project,
                '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'FOWNER',
                '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'DAC_READ_SEARCH']
        script = []
        for index, (src, dst) in enumerate(pairs):
            args += ['--mount', 'type=volume,src=' + src + ',dst=/s' + str(index) + ',readonly',
                     '--mount', 'type=volume,src=' + dst + ',dst=/d' + str(index)]
            script.append('find /d{0} -mindepth 1 -delete && cp -a /s{0}/. /d{0}/'.format(index))
        rig.docker(*args, '--entrypoint', 'sh', image, '-c', ' && '.join(script))

    def facts():
        harness = json.loads(rig.exec('ava_bot', "import json,sqlite3;d=sqlite3.connect('file:/var/lib/ava-bot/harness/agent.db?mode=ro',uri=True);"
                                      "print(json.dumps(sorted(r[0] for r in d.execute('SELECT turn_id FROM turn_state'))))"))
        return {'links': links(rig), 'binding': one(rig, 'SELECT install_id,first_connected_at FROM bot_install'),
                'drafts': rig.query("SELECT id,state,deadline FROM chat_action_intents WHERE state='draft' ORDER BY id"),
                'harness_turns': harness, 'agent_generation': one(rig, 'SELECT generation FROM agent_install')['generation']}

    scenario(rig, 'f4-pending-card', 'combined_result_prepare')
    before = facts()
    services = list(rig.config['services'])
    rig.compose('stop', '-t', '60', *services)
    copy([(rig.config['volumes'][n]['name'], rig.config['volumes'][n + '_physical_copy']['name']) for n in names])
    started = time.time()
    rig.compose('start', 'namespace', 'peers', 'docker_proxy', 'engine', 'admin_ui', 'ava_bot')
    rig.wait(lambda: core_health(rig), timeout=60)
    rig.wait(lambda: one(rig, 'SELECT health FROM agent_install')['health'] == 'bootstrapped', timeout=120)
    rig.wait(lambda: (lambda r: r['last_seen_at'] > started + 5 and json.loads(r['health'])['state'] == 'ready')(
        one(rig, 'SELECT last_seen_at,health FROM bot_install')), timeout=120)
    # Drift after the copy: a new link and new harness turns that the restore must remove.
    ask(rig, 'f4-drift', 10211, 'F4 change after the physical copy', timeout=120)
    drift = facts()
    rig.compose('stop', '-t', '60', *services)
    copy([(rig.config['volumes'][n + '_physical_copy']['name'], rig.config['volumes'][n]['name']) for n in names])
    started = time.time()
    rig.compose('start', 'namespace', 'peers', 'docker_proxy', 'engine', 'admin_ui', 'ava_bot')
    rig.wait(lambda: core_health(rig), timeout=60)
    rig.wait(lambda: one(rig, 'SELECT health FROM agent_install')['health'] == 'bootstrapped', timeout=120)
    rig.wait(lambda: (lambda r: r['last_seen_at'] > started + 5 and json.loads(r['health'])['state'] == 'ready')(
        one(rig, 'SELECT last_seen_at,health FROM bot_install')), timeout=120)
    after = facts()
    reply = ask(rig, 'f4-after', 10001, 'F4 after physical restore', timeout=120)
    restored = {k: after[k] == before[k] for k in ('links', 'binding', 'drafts', 'harness_turns')}
    ok = all(restored.values()) and drift['links'] != before['links'] and reply['reply']['body']['text'] == ANSWER
    return {'result': 'not_run' if ok else 'fail', 'layer': 'compose', 'physical_restore': 'pass' if ok else 'fail',
            'restored_equal': restored, 'drift_removed': drift['links'] != after['links'],
            'generation_before_after': [before['agent_generation'], after['agent_generation']],
            'answer_after_restore': reply['reply']['body']['text'],
            'not_exercised': 'account backup import with credential rotation and package re-pair',
            'note': 'row result stays not_run until account import is exercised; physical restore is reported separately'}


def _admin_restart(rig, label, contained_harness_crash):
    bot = container(rig, 'ava_bot')
    prepared = scenario(rig, label + '-prepare', 'restart_prepare')
    crash = None
    if contained_harness_crash:
        generation = one(rig, 'SELECT generation FROM agent_install')['generation']
        rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-crash-harness').touch()")
        rig.wait(lambda: one(rig, 'SELECT generation,health FROM agent_install')['generation'] > generation
                 and one(rig, 'SELECT health FROM agent_install')['health'] == 'bootstrapped', timeout=120)
        crash = {'generation_before': generation, 'generation_after': one(rig, 'SELECT generation FROM agent_install')['generation']}
    admin = container(rig, 'admin_ui')
    scenario(rig, label + '-confirm', 'restart_confirm')
    confirmed = time.time()
    rig.wait(lambda: container(rig, 'admin_ui')['started_at'] != admin['started_at'], timeout=180)
    restarted_after = time.time() - confirmed
    rig.wait(lambda: core_health(rig), timeout=90)
    finished = scenario(rig, label + '-finish', 'restart_finish')
    now = container(rig, 'ava_bot')
    ok = (finished['result'] == 'pass' and now['id'] == bot['id'] and now['started_at'] == bot['started_at']
          and now['restarts'] == bot['restarts'])
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'contained_harness_crash': crash,
            'admin_restarted_after_confirm_s': restarted_after,
            'card': prepared['card']['body']['text'], 'outcome': finished['outcome']['body']['text'],
            'core_intent_state': finished['core_intent']['state'], 'package_unchanged': now == bot or (
                now['id'] == bot['id'] and now['started_at'] == bot['started_at'])}


def flow6(rig):
    """Pending Admin restart card, contained harness crash, then the original card executes and verifies."""
    return _admin_restart(rig, 'flow6', True)


def flow7(rig):
    """Admin restart through chat with the package polling throughout and never restarted."""
    return _admin_restart(rig, 'flow7', False)


def f4_import(rig):
    """Account import through the Admin API: credentials rotate; the package and harness store keep working."""
    harness = lambda: json.loads(rig.exec('ava_bot', "import json,sqlite3;d=sqlite3.connect('file:/var/lib/ava-bot/harness/agent.db?mode=ro',uri=True);"
                                          "print(json.dumps(sorted(r[0] for r in d.execute('SELECT turn_id FROM turn_state'))))"))
    before = {'harness_turns': harness(), 'binding': one(rig, 'SELECT install_id,first_connected_at FROM bot_install'),
              'agent': one(rig, 'SELECT generation,health FROM agent_install')}
    started = time.time()
    result = scenario(rig, 'f4-account-import', 'account_import')
    rig.wait(lambda: (lambda r: r['last_seen_at'] > started + 5 and json.loads(r['health'])['state'] == 'ready')(
        one(rig, 'SELECT last_seen_at,health FROM bot_install')), timeout=120)
    rig.wait(lambda: json.loads(rig.exec('admin_ui', AVAILABLE)), timeout=120)
    after = {'harness_turns': harness(), 'binding': one(rig, 'SELECT install_id,first_connected_at FROM bot_install'),
             'agent': one(rig, 'SELECT generation,health FROM agent_install')}
    reply = ask(rig, 'f4-import-after', 10001, 'F4 after account import', timeout=120)
    rotated = all(result['after']['token_versions'].get(k, 0) > v for k, v in result['before']['token_versions'].items()
                  if k in result['after']['token_versions'])
    service_rotated = result['before']['service_tokens'] != result['after']['service_tokens']
    ok = (result['import_status'] == 200 and result['archive_has_accounts'] and result['old_session_status'] == 401
          and result['relogin_status'] == 200 and rotated and set(before['harness_turns']) <= set(after['harness_turns'])
          and before['binding'] == after['binding'] and reply['reply']['body']['text'] == ANSWER)
    return {'result': 'pass' if ok else 'fail', 'layer': 'compose', 'import': result, 'session_versions_bumped': rotated,
            'service_tokens_changed': service_rotated, 'before': before, 'after': after,
            'next_message': reply['reply']['body']['text'], 'next_message_agent_lane': reply['agent_lane']}


def i3_core(rig):
    """Core image replaced first (the same Admin image under a new local tag), then the optional refresh fails."""
    tag = 'ava-qualification-i3-admin-upgrade:' + rig.project.rsplit('-', 1)[-1]
    current = rig.config['services']['admin_ui']['image']
    rig.docker('tag', current, tag)
    before = container(rig, 'admin_ui')
    rig.config['services']['admin_ui']['image'] = tag
    rig.save_config()
    rig.compose('up', '-d', '--no-deps', '--force-recreate', '--pull', 'never', 'admin_ui')
    rig.wait(lambda: core_health(rig), timeout=90)
    after = container(rig, 'admin_ui')
    image = json.loads(rig.docker('inspect', after['id']))[0]['Config']['Image']
    upgraded = {'tag': tag, 'image_id': rig.docker('image', 'inspect', '--format', '{{.Id}}', tag),
                'container_before': before['id'], 'container_after': after['id'], 'container_image_ref': image,
                'core_healthy_after_replacement': after['id'] != before['id'] and image == tag}
    rig.wait(lambda: (lambda r: json.loads(r['health'])['state'] == 'ready' and r['last_seen_at'] > time.time() - 30)(
        one(rig, 'SELECT last_seen_at,health FROM bot_install')), timeout=120)
    return i3(rig, boundaries=('build', 'after-recreation'), upgraded=upgraded)


def d2(rig):
    """20 turns from 5 chats on the current package image; cgroup peak memory for the limit decision."""
    rig.compose('restart', '-t', '60', 'ava_bot')
    rig.wait(lambda: json.loads(rig.exec('admin_ui', AVAILABLE)), timeout=120)
    rig.wait(lambda: json.loads(one(rig, 'SELECT health FROM bot_install')['health'])['state'] == 'ready', timeout=120)
    memory = lambda: json.loads(rig.exec('ava_bot', "import json;print(json.dumps({k:open('/sys/fs/cgroup/'+k).read().strip() for k in ('memory.current','memory.peak','memory.max')}))"))
    start_memory = memory()
    peer_post(rig, {'reset_peak': True})
    result = scenario(rig, 'd2-capacity', 'capacity')
    burst = min(result['delivery_times']) - 30
    time.sleep(15)
    state = peer_state(rig)
    rooms = set(result['per_room'])
    rows = [m for m in state['messages'] if m['channel'] == 'telegram' and m['body'].get('chat_id') in rooms
            and m['body'].get('text') == ANSWER and m['at'] >= min(result['delivery_times']) - 1]
    per_room = {room: sum(1 for m in rows if m['body']['chat_id'] == room) for room in rooms}
    ids = [(m['body']['chat_id'], m['result']['message_id']) for m in state['messages'] if m['channel'] == 'telegram' and m['method'] == 'sendMessage']
    end_memory = memory()
    peak = int(end_memory['memory.peak'])
    peak_completions = state['counters'].get('peak_completions')
    lane_turns = rig.query("SELECT count(*) AS n FROM agent_turns t JOIN chat_links l ON l.id=t.sender_link_id WHERE l.channel='telegram' AND l.external_id IN ("
                           + ','.join("'" + r + "'" for r in rooms) + ") AND t.admitted_at>=" + str(burst))[0]['n']
    ok = (result['result'] == 'pass' and set(per_room.values()) == {4} and len(ids) == len(set(ids))
          and peak_completions is not None and peak_completions <= 4)
    return {'result': 'pass' if ok else 'fail', 'layer': 'image', 'image': rig.config['services']['ava_bot']['image'],
            'elapsed': result['elapsed'], 'per_room_after_15s': per_room, 'outbound_ids_unique': len(ids) == len(set(ids)),
            'memory_at_start': start_memory, 'memory_at_end': end_memory, 'peak_bytes': peak,
            'peak_mib': round(peak / 2**20, 1), 'peak_plus_50_percent_mib': round(peak * 1.5 / 2**20, 1),
            'peak_concurrent_completions': peak_completions, 'agent_lane_turns_in_burst': lane_turns,
            'lane': 'agent' if lane_turns >= 20 else 'mixed or Ask AVA'}


def d4slack(rig):
    """Slack leg of the unknown pre-restart card: prepare, restart the package, tap."""
    scenario(rig, 'd4-slack-prepare', 'slack_card_prepare')
    generation = one(rig, 'SELECT generation FROM agent_install')['generation']
    started = time.time()
    rig.compose('restart', '-t', '20', 'ava_bot')
    rig.wait(lambda: one(rig, 'SELECT generation,health FROM agent_install')['generation'] > generation, timeout=120)
    rig.wait(lambda: peer_state(rig)['slack_connections'] >= 1, timeout=60)
    restarted = time.time() - started
    tapped = scenario(rig, 'd4-slack-tap', 'slack_card_tap')
    return {'result': tapped['result'], 'layer': 'compose', 'restart_seconds': restarted, 'tap': tapped}


ROWS = {'D4slack': d4slack, 'D2': d2, 'I3core': i3_core, 'F4import': f4_import, 'flow6': flow6, 'flow7': flow7, 'F4': f4, 'A5': a5, 'I3': i3, 'A4': a4, 'C3': c3, 'C5': c5, 'D3': d3, 'D1': d1, 'D5': d5, 'D6': d6}
from removal import k1, k2, k3, k4, k5
ROWS.update({'K1':k1,'K2':k2,'K3':k3,'K4':k4,'K5':k5})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('rows', nargs='+', choices=sorted(ROWS))
    args = parser.parse_args()
    rig = Rig.attach(args.directory)
    for name in args.rows:
        started = time.time()
        try:
            # Every row starts from the neutral fixture state; a previous row's faults never leak.
            # K4 and K5 run on the volume copy; K3 has stopped this source rig by then.
            if name not in ('K4', 'K5'):
                control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
            row = ROWS[name](rig)
        except Exception as exc:
            row = {'result': 'fail', 'layer': 'compose', 'error': type(exc).__name__ + ': ' + str(exc),
                   'traceback': traceback.format_exc().splitlines()[-12:]}
        row['seconds'] = time.time() - started
        rig.record('row-' + name, row)
        print(name, row['result'], flush=True)


if __name__ == '__main__':
    main()

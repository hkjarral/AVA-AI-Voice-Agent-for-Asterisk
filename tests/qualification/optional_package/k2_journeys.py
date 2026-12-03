"""Restart and removal card journeys on owned disposable rigs. Synthetic data only.

Usage: python k2_journeys.py <group> --directory DIR --prefix 10.253.x [--keep]
Groups: restart (J1 J2 J3 J6), boot (J4 J5 J10), keep (J7 J9keep), erase (J8 J9erase),
legacy (J11), gate (D4telegram D4slack flow1 flow6), k (K1-K5; needs QUALIFICATION_COPY_PREFIXES).

Every journey writes ``row-<name>.json`` with ``result``, ``layer``, named ``checks`` and
evidence. A failed check is recorded as fail with its observation; nothing is retried.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from run import Rig, SOURCE
import rows as R
import removal as RM

ADMIN = 'ava-k2-admin:24e0e0e4'
PACKAGE = 'ava-k2-package:24e0e0e4'
PREV_ADMIN = 'ava-k2-admin-prev:d2f4e156'
PREV_PACKAGE = 'ava-k2-package-prev:d2f4e156'
ANSWER = R.ANSWER
EXPIRED = 'That card is for another chat or has expired. Repeat your request to get a new one.'
WA_EXPIRED = 'That card has expired. Ask again to get a new one.'
POLL_SECONDS = 15
FIX = Path(__file__).resolve().parent


def K(rig, label, *args):
    output = rig.compose('exec', '-T', 'admin_ui', 'python', '/fixture/k2_scenario.py', *args)
    lines = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
    rig.record('k2-' + label, lines)
    return lines[-1] if lines else None


def flag(rig, name, on=True):
    rig.exec('ava_bot', "from pathlib import Path;p=Path('/tmp/" + name + "');" + ('p.touch()' if on else 'p.unlink(missing_ok=True)'))


def active(rig, slug='synthetic_secondary'):
    return rig.exec('admin_ui', "from agents_store import AgentsStore\nwith AgentsStore() as s: print(int(bool(s.get_by_slug('" + slug + "')['is_active'])))") == '1'


def greeting(rig, slug):
    return rig.exec('admin_ui', "from agents_store import AgentsStore\nwith AgentsStore() as s: print(s.get_by_slug('" + slug + "')['greeting'])")


def toggle(rig):
    return {'slug': 'synthetic_secondary', 'enabled': not active(rig)}


def draft_id(rig, room):
    return R.one(rig, "SELECT id FROM chat_action_intents WHERE room='" + str(room) + "' AND state='draft' ORDER BY created DESC LIMIT 1")['id']


def intent(rig, ident):
    return R.one(rig, "SELECT id,state,result FROM chat_action_intents WHERE id='" + ident + "'")


def turn_of(rig, ref):
    return R.one(rig, "SELECT t.turn_id,t.state,t.finished_at FROM agent_action_refs r JOIN agent_turns t ON t.turn_id=r.turn_id WHERE r.ref_id='" + ref + "'")


def turn(rig, turn_id):
    return R.one(rig, "SELECT turn_id,state,finished_at FROM agent_turns WHERE turn_id='" + turn_id + "'")


def receipts(rig, item, action=None):
    return rig.query("SELECT action,used,expires FROM chat_decision_cards WHERE item='" + item + "'"
                     + (" AND action='" + action + "'" if action else '') + ' ORDER BY rowid')


def resumes(rig, ref):
    return rig.query("SELECT kind,outcome,outcome_seq FROM agent_resumes WHERE ref_id='" + ref + "'")


def boots(rig):
    return {r['channel']: r for r in rig.query('SELECT channel,boot_id,last_seen,ready FROM chat_call_boots')}


def pstate(rig, label, pid):
    return K(rig, label, 'proposal_state', pid)


def room_texts(rig, room, since):
    return [m['body'].get('text', '') for m in R.texts(rig, room, since)]


def wait_text(rig, room, since, match, timeout=20):
    test = match if callable(match) else (lambda text: text == match)
    found = rig.wait(lambda: next((m for m in R.texts(rig, room, since) if test(m['body'].get('text', ''))), None), timeout=timeout)
    return {'text': found['body'].get('text'), 'after_s': round(found['at'] - since, 2)}


def confirmed(rig, room, since):
    return len([t for t in room_texts(rig, room, since) if 'AVA confirmed' in t])


def done_count(rig, room):
    return R.one(rig, "SELECT count(*) AS n FROM chat_action_intents WHERE room='" + str(room) + "' AND state='done'")['n']


def verdict(checks, layer='compose', **evidence):
    return {'result': 'pass' if checks and all(checks.values()) else 'fail', 'layer': layer, 'checks': checks, **evidence}


def package_restart(rig):
    """Stop then start the package container; time Core's registration of the new channel boot."""
    before = boots(rig)
    started = time.time()
    rig.compose('stop', '-t', '20', 'ava_bot')
    stopped = time.time()
    rig.compose('start', 'ava_bot')
    up = time.time()
    after = rig.wait(lambda: (lambda b: b if b.get('telegram') and b['telegram']['boot_id'] != before['telegram']['boot_id'] else None)(boots(rig)), timeout=90)
    registered = time.time()
    return {'stop_s': round(stopped - started, 2), 'started_at': up, 'telegram_boot_registered_after_start_s': round(registered - up, 2),
            'boots_before': before, 'boots_after': after}


class Runner:
    def __init__(self, rig):
        self.rig = rig
        self.results = {}

    def row(self, name, fn, layer='compose'):
        started = time.time()
        try:
            row = fn()
        except Exception as exc:
            row = {'result': 'fail', 'layer': layer, 'error': type(exc).__name__ + ': ' + str(exc),
                   'traceback': traceback.format_exc().splitlines()[-14:]}
        row['seconds'] = round(time.time() - started, 1)
        self.rig.record('row-' + name, row)
        self.results[name] = row['result']
        print(time.strftime('%H:%M:%S'), name, row['result'], row['seconds'], flush=True)
        return row


# ---------------------------------------------------------------- J1 J2 J3 J6

def restart_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    state = {}

    def setup():
        for room in (10401, 10402, 10403, 10404):
            K(rig, 'link-' + str(room), 'link', str(room))
        # J3: an applied proposal whose result card offers Undo.
        p3 = K(rig, 'j3-proposal', 'proposal', '10403', 'synthetic_primary', 'Synthetic hello J3 applied.')
        K(rig, 'j3-privacy', 'proposal_privacy', '10403')
        K(rig, 'j3-card', 'card', '10403', 'proposal.apply', json.dumps({'id': p3['id']}), 'j3')
        t = time.time()
        K(rig, 'j3-apply', 'tap', 'j3', 'apply')
        applied = wait_text(rig, 10403, t, lambda x: x.startswith('Result: Applied'))
        K(rig, 'j3-undo-find', 'find_button', 'j3', 'undo', 'j3-undo')
        state['j3'] = {'id': p3['id'], 'applied': applied, 'proposal': pstate(rig, 'j3-before', p3['id']),
                       'greeting': greeting(rig, 'synthetic_primary'), 'undo': receipts(rig, p3['id'], 'undo'),
                       'turn': turn_of(rig, p3['id'])}
        # J2: a pending proposal card.
        p2 = K(rig, 'j2-proposal', 'proposal', '10402', 'synthetic_secondary', 'Synthetic hello J2 pending.')
        K(rig, 'j2-privacy', 'proposal_privacy', '10402')
        K(rig, 'j2-card', 'card', '10402', 'proposal.apply', json.dumps({'id': p2['id']}), 'j2')
        state['j2'] = {'id': p2['id'], 'proposal': pstate(rig, 'j2-before', p2['id']), 'turn': turn_of(rig, p2['id']),
                       'receipts': receipts(rig, p2['id']), 'greeting': greeting(rig, 'synthetic_secondary')}
        # J1 and J6: pending action cards for the same request; J1 also queues a follow-up.
        inputs = toggle(rig)
        K(rig, 'j1-card', 'card', '10401', 'agent.set_enabled', json.dumps(inputs), 'j1')
        i1 = draft_id(rig, 10401)
        K(rig, 'j1-followup', 'send', '10401', 'Synthetic J1 follow-up queued behind the card')
        queued = rig.wait(lambda: K(rig, 'j1-facts-before', 'facts', 'j1')['queue'] >= 1, timeout=30)
        state['j1'] = {'id': i1, 'inputs': inputs, 'turn': turn_of(rig, i1), 'queued': queued, 'receipts': receipts(rig, i1)}
        K(rig, 'j6-card', 'card', '10404', 'agent.set_enabled', json.dumps(inputs), 'j6')
        i6 = draft_id(rig, 10404)
        state['j6'] = {'id': i6, 'inputs': inputs, 'turn': turn_of(rig, i6)}
        state['active_before'] = active(rig)
        state['awaiting_before'] = {k: state[k]['turn']['state'] for k in ('j1', 'j2', 'j6')}
        state['restart'] = package_restart(rig)
        rig.record('restart-state', state)
        return state

    try:
        setup()
    except Exception as exc:
        for name in ('J1', 'J2', 'J3', 'J6'):
            run.row(name, lambda e=exc: (_ for _ in ()).throw(e))
        return
    up = state['restart']['started_at']

    def j1():
        s = state['j1']
        settled = rig.wait(lambda: (lambda t: t if t['state'] != 'awaiting' else None)(turn(rig, s['turn']['turn_id'])), timeout=60)
        settled_at = time.time()
        queued_answer = wait_text(rig, 10401, up, ANSWER, timeout=90)
        t = time.time()
        K(rig, 'j1-old-tap', 'tap', 'j1')
        reply = wait_text(rig, 10401, t, EXPIRED, timeout=15)
        time.sleep(3)
        new = R.ask(rig, 'j1-new', 10401, 'Synthetic J1 new message after restart', timeout=60)
        registered = up + state['restart']['telegram_boot_registered_after_start_s']
        checks = {
            'was_awaiting_before_restart': state['awaiting_before']['j1'] == 'awaiting',
            'chat_freed_within_one_poll_of_boot_registration': settled_at - registered <= POLL_SECONDS,
            'queued_follow_up_answered': queued_answer['text'] == ANSWER,
            'old_tap_expired_wording': reply['text'] == EXPIRED,
            'nothing_executed': active(rig) == state['active_before'] and done_count(rig, 10401) == 0,
            'draft_lapsed': intent(rig, s['id']) is None and any(r['outcome'] == 'expired' for r in resumes(rig, s['id'])),
            'old_receipts_retired': all(r['used'] == 1 for r in receipts(rig, s['id'])),
            'new_message_answered': new['reply']['body']['text'] == ANSWER,
        }
        return verdict(checks, turn_after=settled, settled_after_start_s=round(settled_at - up, 2),
                       settled_after_registration_s=round(settled_at - registered, 2), queued_answer=queued_answer,
                       old_tap_reply=reply, resumes=resumes(rig, s['id']), receipts=receipts(rig, s['id']),
                       restart=state['restart'], new_message=new['reply']['body']['text'])

    def j2():
        s = state['j2']
        settled = rig.wait(lambda: (lambda t: t if t['state'] != 'awaiting' else None)(turn(rig, s['turn']['turn_id'])), timeout=60)
        after = pstate(rig, 'j2-after', s['id'])
        t = time.time()
        K(rig, 'j2-old-tap', 'tap', 'j2', 'apply')
        reply = wait_text(rig, 10402, t, EXPIRED, timeout=15)
        time.sleep(3)
        after_tap = pstate(rig, 'j2-after-tap', s['id'])
        K(rig, 'j2-reissue', 'card', '10402', 'proposal.apply', json.dumps({'id': s['id']}), 'j2b')
        t = time.time()
        K(rig, 'j2-reissue-apply', 'tap', 'j2b', 'apply')
        applied = wait_text(rig, 10402, t, lambda x: x.startswith('Result: Applied'), timeout=20)
        final = pstate(rig, 'j2-final', s['id'])
        checks = {
            'was_awaiting_before_restart': state['awaiting_before']['j2'] == 'awaiting',
            'chat_freed': settled['state'] != 'awaiting',
            'proposal_still_pending_in_core': after['state'] == 'pending' and after_tap['state'] == 'pending',
            'proposal_row_and_history_unchanged': after['proposal'] == s['proposal']['proposal'] and after['decisions'] == s['proposal']['decisions'] == [],
            'old_card_retired': all(r['used'] == 1 for r in receipts(rig, s['id'], 'apply')[:len(s['receipts'])]),
            'old_tap_expired_wording': reply['text'] == EXPIRED,
            'old_tap_changed_nothing': after_tap['state'] == 'pending' and after_tap['proposal'] == s['proposal']['proposal'],
            'reissue_applies': applied['text'].startswith('Result: Applied') and final['state'] == 'approved'
                               and greeting(rig, 'synthetic_secondary') == 'Synthetic hello J2 pending.',
        }
        return verdict(checks, turn_after=settled, proposal_before=s['proposal'], proposal_after=after,
                       old_tap_reply=reply, reissue_result=applied, final_state=final['state'])

    def j3():
        s = state['j3']
        after = pstate(rig, 'j3-after', s['id'])
        undo_after = receipts(rig, s['id'], 'undo')
        t = time.time()
        K(rig, 'j3-old-undo', 'tap', 'j3', 'undo', 'j3-undo')
        reply = wait_text(rig, 10403, t, EXPIRED, timeout=15)
        time.sleep(3)
        final = pstate(rig, 'j3-final', s['id'])
        undone = R.one(rig, "SELECT count(*) AS n FROM chat_approval_results WHERE item='" + s['id'] + "' AND action='undo'")['n']
        checks = {
            'undo_card_live_before_restart': any(r['used'] == 0 for r in s['undo']),
            'proposal_stays_applied': after['state'] == s['proposal']['state'] == final['state'] == 'approved',
            'applied_value_kept': greeting(rig, 'synthetic_primary') == s['greeting'] == 'Synthetic hello J3 applied.',
            'undo_card_retired': all(r['used'] == 1 and r['expires'] == 0 for r in undo_after),
            'old_undo_tap_expired_wording': reply['text'] == EXPIRED,
            'nothing_undone': undone == 0,
        }
        return verdict(checks, undo_before=s['undo'], undo_after=undo_after, old_tap_reply=reply, proposal_state=final['state'])

    def j6():
        s = state['j6']
        t = time.time()
        K(rig, 'j6-old-tap-1', 'tap', 'j6')
        first = wait_text(rig, 10404, t, EXPIRED, timeout=15)
        K(rig, 'j6-fresh', 'card', '10404', 'agent.set_enabled', json.dumps(s['inputs']), 'j6b')
        fresh = draft_id(rig, 10404)
        t = time.time()
        K(rig, 'j6-old-tap-late', 'tap', 'j6')
        late = wait_text(rig, 10404, t, EXPIRED, timeout=15)
        time.sleep(3)
        not_yet = {'active': active(rig), 'fresh': intent(rig, fresh)}
        t = time.time()
        K(rig, 'j6-fresh-tap', 'tap', 'j6b')
        rig.wait(lambda: active(rig) == s['inputs']['enabled'] and intent(rig, fresh)['state'] == 'done', timeout=30)
        rig.wait(lambda: confirmed(rig, 10404, t) >= 1, timeout=30)
        K(rig, 'j6-fresh-tap-again', 'tap', 'j6b')
        K(rig, 'j6-old-tap-after', 'tap', 'j6')
        time.sleep(10)
        checks = {
            'was_awaiting_before_restart': state['awaiting_before']['j6'] == 'awaiting',
            'old_tap_expired_wording': first['text'] == EXPIRED and late['text'] == EXPIRED,
            'old_tap_never_executes': not_yet['active'] == state['active_before'] and not_yet['fresh']['state'] == 'draft'
                                      and intent(rig, s['id']) is None,
            'fresh_card_is_a_new_request': fresh != s['id'],
            'fresh_card_executes_once': done_count(rig, 10404) == 1 and confirmed(rig, 10404, t) == 1
                                        and active(rig) == s['inputs']['enabled'],
        }
        return verdict(checks, old_id=s['id'], fresh_id=fresh, before_fresh_tap=not_yet,
                       texts_after_fresh_tap=room_texts(rig, 10404, t))

    run.row('J1', j1)
    run.row('J2', j2)
    run.row('J3', j3)
    run.row('J6', j6)


# ---------------------------------------------------------------- J4 J5 J10

def boot_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def neutral():
        R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def j4():
        neutral()
        K(rig, 'j4-link', 'link', '10501')
        inputs = toggle(rig)
        K(rig, 'j4-card', 'card', '10501', 'agent.set_enabled', json.dumps(inputs), 'j4')
        ident = draft_id(rig, 10501)
        generation = R.one(rig, 'SELECT generation FROM agent_install')['generation']
        before = {'boots': boots(rig), 'container': R.container(rig, 'ava_bot'), 'turn': turn_of(rig, ident), 'active': active(rig)}
        flag(rig, 'qualification-crash-harness')
        rig.wait(lambda: R.one(rig, 'SELECT generation,health FROM agent_install')['generation'] > generation
                 and R.one(rig, 'SELECT health FROM agent_install')['health'] == 'bootstrapped', timeout=120)
        time.sleep(POLL_SECONDS + 5)  # one periodic channel Health after the harness restart
        after = {'boots': boots(rig), 'container': R.container(rig, 'ava_bot'), 'turn': turn_of(rig, ident),
                 'intent': intent(rig, ident), 'receipts': receipts(rig, ident), 'status': R.bot_status(rig),
                 'generation': R.one(rig, 'SELECT generation FROM agent_install')['generation']}
        t = time.time()
        K(rig, 'j4-tap', 'tap', 'j4')
        rig.wait(lambda: intent(rig, ident)['state'] == 'done' and active(rig) == inputs['enabled'], timeout=30)
        rig.wait(lambda: confirmed(rig, 10501, t) >= 1, timeout=30)
        K(rig, 'j4-tap-again', 'tap', 'j4')
        time.sleep(10)
        checks = {
            'harness_restarted_in_place': after['generation'] > generation and after['status']['harness']['restarts'] >= 1
                                          and after['container']['started_at'] == before['container']['started_at'],
            'channel_boot_unchanged': all(after['boots'][c]['boot_id'] == before['boots'][c]['boot_id'] for c in before['boots']),
            'card_still_pending': after['intent']['state'] == 'draft' and all(r['used'] == 0 for r in after['receipts'])
                                  and after['turn']['state'] == 'awaiting',
            'old_card_executes_once': done_count(rig, 10501) == 1 and confirmed(rig, 10501, t) == 1 and active(rig) == inputs['enabled'],
        }
        return verdict(checks, before=before, after=after, texts_after_tap=room_texts(rig, 10501, t))

    def j5():
        neutral()
        K(rig, 'j5-link', 'link', '10502')
        inputs = toggle(rig)
        before = boots(rig)
        rig.compose('stop', '-t', '20', 'ava_bot')
        rig.compose('start', 'ava_bot')
        up = time.time()
        registered = rig.wait(lambda: (lambda b: b if b['telegram']['boot_id'] != before['telegram']['boot_id'] else None)(boots(rig)), timeout=90)
        registered_at = time.time()
        # Native updates dated before channel activation are dropped by design; send the
        # first inbound a moment after registration, well inside one periodic Health.
        time.sleep(3)
        card = K(rig, 'j5-card', 'card', '10502', 'agent.set_enabled', json.dumps(inputs), 'j5', 'Synthetic first inbound after restart')
        card_at = card['card']['at']
        ident = draft_id(rig, 10502)
        origin = R.one(rig, "SELECT boot_id FROM chat_card_origins WHERE item='" + ident + "'")
        seen = [boots(rig)['telegram']['last_seen']]
        # Two later periodic Health reports from the same boot.
        rig.wait(lambda: boots(rig)['telegram']['last_seen'] > seen[0] + 1, timeout=60)
        seen.append(boots(rig)['telegram']['last_seen'])
        rig.wait(lambda: boots(rig)['telegram']['last_seen'] > seen[1] + 1, timeout=60)
        seen.append(boots(rig)['telegram']['last_seen'])
        held = {'intent': intent(rig, ident), 'receipts': receipts(rig, ident), 'boot': boots(rig)['telegram']}
        t = time.time()
        K(rig, 'j5-tap', 'tap', 'j5')
        rig.wait(lambda: intent(rig, ident)['state'] == 'done' and active(rig) == inputs['enabled'], timeout=30)
        rig.wait(lambda: confirmed(rig, 10502, t) >= 1, timeout=30)
        K(rig, 'j5-tap-again', 'tap', 'j5')
        time.sleep(10)
        checks = {
            'first_inbound_after_restart_got_card': card_at > up and card['elapsed'] < 30,
            'card_minted_before_next_periodic_health': card_at < seen[1],
            'card_stamped_with_current_boot': origin is not None and origin['boot_id'] == registered['telegram']['boot_id'] == held['boot']['boot_id'],
            'card_survives_periodic_health': held['intent']['state'] == 'draft' and all(r['used'] == 0 for r in held['receipts']),
            'approve_executes_once': done_count(rig, 10502) == 1 and confirmed(rig, 10502, t) == 1 and active(rig) == inputs['enabled'],
        }
        return verdict(checks, registered_after_start_s=round(registered_at - up, 2), card_after_start_s=round(card_at - up, 2),
                       health_last_seen=seen, card_at=card_at, origin=origin, held=held)

    def floor_files(install):
        code = ("import json,os;d='/var/lib/ava-bot';i='" + install + "';"
                "f=lambda n:open(os.path.join(d,n),'rb').read() if os.path.exists(os.path.join(d,n)) else None;"
                "a=f('health-time.'+i);m=f('health-time-initialized.'+i);"
                "print(json.dumps({'floor_ns':int.from_bytes(a,'big') if a else None,'marker_present':m is not None}))")
        return json.loads(rig.exec('ava_bot', code))

    def serving(since, label, timeout=60):
        try:
            reply = R.ask(rig, label, 10001, 'Synthetic J10 probe ' + label, timeout=timeout)
            return reply['reply']['body']['text'] == ANSWER
        except Exception:
            return False

    def unready_view(label, since):
        time.sleep(45)
        probe_at = time.time()
        R.telegram(rig, 10001, 'Synthetic J10 inbound while signing metadata is unusable ' + label)
        time.sleep(20)
        logs = rig.compose('logs', '--no-color', '--since', str(int(time.time() - since) + 5) + 's', 'ava_bot')
        return {'summary_connection': RM.summary(rig)['connection'], 'bot_install': R.one(rig, 'SELECT health,last_seen_at FROM bot_install'),
                'telegram_boot': boots(rig).get('telegram'), 'now': time.time(), 'status_file': R.bot_status(rig),
                'replies_to_probe': room_texts(rig, 10001, probe_at),
                'log_lines_mentioning_failure': [l for l in logs.splitlines() if any(w in l.lower() for w in ('pairing', 'signing', 'health', 'error', 'boot'))][-20:]}

    def recover_by_erase(label):
        old = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
        RM.remove(rig, erase=True)
        rig.install(enable_harness=True)
        rig.compose('exec', '-T', 'admin_ui', 'python', '/fixture/seed.py')
        rig.wait(lambda: RM.summary(rig)['connection']['status'] == 'online', timeout=120)
        rig.scenario('answer')
        new = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
        return {'old_install': old, 'new_install': new, 'serving': serving(time.time(), 'recovered-' + label),
                'files': floor_files(new)}

    def j10():
        neutral()
        install = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
        partial = {}
        keep = lambda key, value: (partial.__setitem__(key, value), rig.record('j10-partial', partial))
        normal = []
        for n in range(2):
            files_before = floor_files(install)
            restart = package_restart(rig)
            rig.wait(lambda: boots(rig)['telegram']['ready'] == 1 and boots(rig)['telegram']['last_seen'] >= restart['started_at'] - 1, timeout=60)
            time.sleep(8)  # registration precedes channel activation; updates before activation are dropped
            ok = serving(time.time(), 'normal-' + str(n))
            normal.append({'files_before': files_before, 'files_after': floor_files(install), 'serving': ok,
                           'registered_after_start_s': restart['telegram_boot_registered_after_start_s']})
            keep('normal', normal)
        # Missing initialized floor (marker kept).
        since = time.time()
        rig.exec('ava_bot', "import os;os.unlink('/var/lib/ava-bot/health-time." + install + "')")
        package_restart_missing = None
        try:
            package_restart_missing = package_restart(rig)
        except AssertionError:
            package_restart_missing = 'no new boot registered'
        missing = unready_view('missing', since)
        missing['restart'] = package_restart_missing
        missing['files'] = floor_files(install)
        keep('missing', missing)
        recovered_missing = recover_by_erase('missing')
        keep('recovered_missing', recovered_missing)
        # Corrupt marker on the fresh installation.
        install2 = recovered_missing['new_install']
        since = time.time()
        rig.exec('ava_bot', "p='/var/lib/ava-bot/health-time-initialized." + install2 + "';f=open(p,'r+b');f.write(bytes(32));f.close()")
        try:
            corrupt_restart = package_restart(rig)
        except AssertionError:
            corrupt_restart = 'no new boot registered'
        corrupt = unready_view('corrupt', since)
        corrupt['restart'] = corrupt_restart
        keep('corrupt', corrupt)
        recovered_corrupt = recover_by_erase('corrupt')
        keep('recovered_corrupt', recovered_corrupt)

        def unready(view):
            return ANSWER not in view['replies_to_probe'] and (view['telegram_boot'] is None or view['now'] - view['telegram_boot']['last_seen'] > 45)

        def visible(view):
            c = view['summary_connection']
            return c.get('status') != 'online' or bool(c.get('install_error') or c.get('install_error_detail'))

        checks = {
            'normal_restarts_do_not_trip': all(n['serving'] and n['files_after']['floor_ns'] and n['files_after']['floor_ns'] > (n['files_before']['floor_ns'] or 0) for n in normal),
            'missing_floor_fails_closed': unready(missing),
            'missing_floor_reason_visible_in_admin': visible(missing),
            'missing_floor_recovers_by_erase_and_reinstall': recovered_missing['serving'] and recovered_missing['new_install'] != install
                                                            and recovered_missing['files']['marker_present'],
            'corrupt_marker_fails_closed': unready(corrupt),
            'corrupt_marker_reason_visible_in_admin': visible(corrupt),
            'corrupt_marker_recovers_by_erase_and_reinstall': recovered_corrupt['serving'] and recovered_corrupt['new_install'] != install2,
        }
        return verdict(checks, normal=normal, missing=missing, recovered_missing=recovered_missing,
                       corrupt=corrupt, recovered_corrupt=recovered_corrupt,
                       documented_path='docs/ava-bot.md "Remove and erase" then Reinstall (no page names this failure)')

    run.row('J4', j4)
    run.row('J5', j5)
    run.row('J10', j10)


# ---------------------------------------------------------------- J7 J9keep

def interrupted(phase):
    """Interrupt the real installer right after Core records a removal phase."""
    import optional_install
    original = optional_install.Installer.core
    state = {'armed': True, 'hit': False}

    def core(self, op, **kwargs):
        result = original(self, op, **kwargs)
        if state['armed'] and op == 'removal-phase' and kwargs.get('phase') == phase:
            state['armed'] = False
            state['hit'] = True
            raise RuntimeError('synthetic interruption after removal phase ' + phase)
        return result
    return original, core, state


def remove_interrupted(rig, phase, erase=False):
    import optional_install
    original, patched, state = interrupted(phase)
    optional_install.Installer.core = patched
    try:
        RM.remove(rig, erase=erase)
        outcome = 'completed'
    except Exception as exc:
        outcome = type(exc).__name__ + ': ' + str(exc)
    finally:
        optional_install.Installer.core = original
    return outcome, state['hit']


def latest_op(rig):
    return R.one(rig, 'SELECT id,kind,state,authoritative,removal_phase FROM optional_migrations ORDER BY epoch DESC LIMIT 1')


def keep_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def j7():
        rig.scenario('native_channels')
        K(rig, 'j7-enable', 'enable', 'agent.set_enabled')  # the chat action switch the Business card needs
        since_prepare = time.time()
        R.scenario(rig, 'j7-business-pending', 'lifecycle_business_prepare')
        old = K(rig, 'j7-old-card', 'wa_find_card', 'j7old', str(since_prepare))
        drafts = rig.query("SELECT id,state,channel FROM chat_action_intents WHERE channel='whatsapp' AND state='draft'")
        old_turns = rig.query("SELECT r.ref_id,t.turn_id,t.state FROM agent_action_refs r JOIN agent_turns t ON t.turn_id=r.turn_id WHERE r.ref_id IN ("
                              + ','.join("'" + d['id'] + "'" for d in drafts) + ')') if drafts else []
        removed_at = time.time()
        RM.remove(rig)
        op = latest_op(rig)
        ledger = RM.private(rig, "import json;print(json.dumps(json.load(open('/fixture/bot_private/lifecycle.json'))))")
        after_removal = {'drafts': [intent(rig, d['id']) for d in drafts],
                         'turns': [turn(rig, t['turn_id']) for t in old_turns],
                         'wa_sent_during_removal': K(rig, 'j7-wa-during', 'wa_messages', str(removed_at))['messages']}
        reinstalled_at = time.time()
        rig.install()
        rig.wait(lambda: RM.summary(rig)['connection']['status'] == 'online', timeout=120)
        time.sleep(20)
        before_inbound = K(rig, 'j7-wa-before-inbound', 'wa_messages', str(reinstalled_at))['messages']
        R.scenario(rig, 'j7-business-resume', 'lifecycle_business_resume')
        t = time.time()
        K(rig, 'j7-old-reply', 'wa_reply', 'j7old')
        time.sleep(8)
        old_reply = K(rig, 'j7-old-reply-out', 'wa_messages', str(t))['messages']
        inputs = toggle(rig)
        new = K(rig, 'j7-new-card', 'wa_card', 'j7new', json.dumps(inputs))
        new_id = R.one(rig, "SELECT id FROM chat_action_intents WHERE channel='whatsapp' AND state='draft' ORDER BY created DESC LIMIT 1")['id']
        t = time.time()
        K(rig, 'j7-new-confirm', 'wa_reply', 'j7new')
        rig.wait(lambda: intent(rig, new_id)['state'] == 'done' and active(rig) == inputs['enabled'], timeout=40)
        # The agent lane's verified confirmation can follow the result by more than one delivery poll.
        rig.wait(lambda: any('AVA confirmed' in m['body'].get('text', '') for m in K(rig, 'j7-new-wait', 'wa_messages', str(t))['messages']), timeout=45)
        time.sleep(5)
        new_out = K(rig, 'j7-new-out', 'wa_messages', str(t))['messages']
        checks = {
            'pending_whatsapp_card_before_removal': bool(drafts) and old is not None,
            'keep_removal_completed': op['authoritative'] == 'removed:kept' and op['state'] == 'completed',
            'no_proactive_notice_to_business_chat': ledger.get('remove:' + op['id'], {}).get('whatsapp:12025550102@s.whatsapp.net') == 'skipped:proactive_claim_required'
                                                    and not any(m['body'].get('number', '').startswith('12025550102') or '12025550102' in json.dumps(m['body']) for m in after_removal['wa_sent_during_removal']),
            'nothing_sent_before_new_inbound_after_reinstall': before_inbound == [],
            'draft_lapsed': all(d is None for d in after_removal['drafts']),
            'no_old_lock': all(t2 is None or t2['state'] != 'awaiting' for t2 in after_removal['turns']),
            'old_card_reply_does_not_execute': not any('AVA confirmed' in m['body'].get('text', '') for m in old_reply),
            'new_card_works_once': new is not None and done_count_channel(rig, 'whatsapp') == 1
                                   and sum('AVA confirmed' in m['body'].get('text', '') for m in new_out) == 1,
        }
        return verdict(checks, removal=op, ledger_entry=ledger.get('remove:' + op['id']), drafts=drafts, after_removal=after_removal,
                       old_card_reply_texts=[m['body'].get('text') for m in old_reply], new_card_texts=[m['body'].get('text') for m in new_out])

    def j9keep():
        K(rig, 'j9k-link', 'link', '10601')
        inputs = toggle(rig)
        K(rig, 'j9k-card', 'card', '10601', 'agent.set_enabled', json.dumps(inputs), 'j9k')
        ident = draft_id(rig, 10601)
        first, hit = remove_interrupted(rig, 'stopped')
        mid = {'op': latest_op(rig), 'container': R.container(rig, 'ava_bot'), 'intent': intent(rig, ident)}
        second_error = None
        try:
            RM.remove(rig)
        except Exception as exc:
            second_error = type(exc).__name__ + ': ' + str(exc)
        done = latest_op(rig)
        third_error = None
        try:
            RM.remove(rig)
        except Exception as exc:
            third_error = type(exc).__name__ + ': ' + str(exc)
        third = latest_op(rig)
        rig.install()
        rig.wait(lambda: RM.summary(rig)['connection']['status'] == 'online', timeout=120)
        t = time.time()
        K(rig, 'j9k-old-tap', 'tap', 'j9k')
        reply = wait_text(rig, 10601, t, EXPIRED, timeout=20)
        answer = R.ask(rig, 'j9k-after', 10601, 'Synthetic J9 after interrupted keep removal', expect='Synthetic offline answer.', timeout=60)
        checks = {
            'interrupted_after_verified_stop': hit and 'synthetic interruption' in first and mid['container']['status'] == 'exited'
                                               and mid['op']['removal_phase'] == 'stopped' and mid['op']['state'] != 'completed',
            'rerun_completes_same_operation': second_error is None and done['id'] == mid['op']['id'] and done['state'] == 'completed'
                                              and done['authoritative'] == 'removed:kept',
            'third_run_is_a_no_op': third_error is None and third == done,
            'draft_lapsed': intent(rig, ident) is None,
            'reinstall_serves_and_old_card_expired': reply['text'] == EXPIRED and answer['reply']['body']['text'].endswith(ANSWER),
        }
        return verdict(checks, first=first, mid=mid, second_error=second_error, done=done, third_error=third_error,
                       old_tap=reply, first_answer=answer['reply']['body']['text'])

    run.row('J7', j7)
    run.row('J9keep', j9keep)


def done_count_channel(rig, channel):
    return R.one(rig, "SELECT count(*) AS n FROM chat_action_intents WHERE channel='" + channel + "' AND state='done'")['n']


# ---------------------------------------------------------------- J8 J9erase

def erase_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def footprint_effects(ident):
        retained = RM.footprint(rig)['retained']
        return {'intent': intent(rig, ident), 'active': active(rig), 'resumes': resumes(rig, ident),
                'dispatches': rig.query("SELECT id,at,kind,result FROM assistant_actions WHERE kind='dispatch' ORDER BY id"),
                'done': R.one(rig, "SELECT count(*) AS n FROM chat_action_intents WHERE state='done'")['n'],
                'assistant_actions_hash': retained['assistant_actions'], 'agent_audit_hash': retained['agent_audit']}

    def j8():
        K(rig, 'j8-link', 'link', '10701')
        K(rig, 'j8-link-pending', 'link', '10702')
        inputs = toggle(rig)
        K(rig, 'j8-card', 'card', '10701', 'agent.set_enabled', json.dumps(inputs), 'j8')
        ident = draft_id(rig, 10701)
        flag(rig, 'qualification-pause-delivery')
        t = time.time()
        K(rig, 'j8-approve', 'tap', 'j8')
        rig.wait(lambda: intent(rig, ident)['state'] == 'done' and active(rig) == inputs['enabled'], timeout=30)
        reply = rig.wait(lambda: R.one(rig, "SELECT r.turn_id,r.reply_seq,r.delivery,r.text FROM agent_replies r JOIN agent_turns t ON t.turn_id=r.turn_id JOIN chat_links l ON l.id=t.sender_link_id "
                                       "WHERE l.channel='telegram' AND l.external_id='10701' AND r.kind='final' AND r.delivery='due' AND r.text LIKE '%AVA confirmed%'"), timeout=60)
        K(rig, 'j8-pending', 'card', '10702', 'agent.set_enabled', json.dumps({'slug': 'synthetic_secondary', 'enabled': not inputs['enabled']}), 'j8p')
        pending = draft_id(rig, 10702)
        before = footprint_effects(ident)
        erased_at = time.time()
        RM.remove(rig, erase=True)
        op = latest_op(rig)
        after = footprint_effects(ident)
        rig.install(enable_harness=True)
        rig.compose('exec', '-T', 'admin_ui', 'python', '/fixture/seed.py')
        rig.wait(lambda: RM.summary(rig)['connection']['status'] == 'online', timeout=120)
        rig.scenario('answer')
        time.sleep(30)
        later = footprint_effects(ident)
        replayed = [m for m in R.peer_state(rig)['messages'] if m['at'] >= erased_at and reply['text'] in m['body'].get('text', '')]
        checks = {
            'effect_approved_before_erase': before['intent']['state'] == 'done' and before['active'] == inputs['enabled'],
            'erase_completed': op['authoritative'] == 'removed:erased' and op['state'] == 'completed',
            'effect_outcome_preserved': after['intent'] == before['intent'] and later['intent'] == before['intent']
                                        and after['resumes'] == before['resumes'] == later['resumes']
                                        and after['dispatches'] == before['dispatches'],
            'effect_never_replayed': later['active'] == before['active'] and later['done'] == before['done']
                                     and later['dispatches'] == before['dispatches'] and replayed == [],
            'unapproved_draft_lapsed': intent(rig, pending) is None,
        }
        flag(rig, 'qualification-pause-delivery', False)
        return verdict(checks, removal=op, before=before, after=after, later=later, held_reply=reply,
                       replayed_messages=len(replayed), approved_after_s=round(time.time() - t, 1))

    def j9erase():
        K(rig, 'j9e-link', 'link', '10703')
        inputs = toggle(rig)
        K(rig, 'j9e-card', 'card', '10703', 'agent.set_enabled', json.dumps(inputs), 'j9e')
        ident = draft_id(rig, 10703)
        install = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
        first, hit = remove_interrupted(rig, 'stopped', erase=True)
        listing = lambda: RM.private(rig, "import pathlib,json;print(json.dumps({n:sorted(p.name for p in (pathlib.Path('/fixture')/n).iterdir()) for n in ('bot_private','bot_public','agent_public')}))")
        mid = {'op': latest_op(rig), 'container': R.container(rig, 'ava_bot'), 'intent': intent(rig, ident),
               'keys': RM.keys(rig), 'stores': listing()}
        second_error = None
        try:
            RM.remove(rig, erase=True)
        except Exception as exc:
            second_error = type(exc).__name__ + ': ' + str(exc)
        done = latest_op(rig)
        after_second = listing()
        receipt = R.one(rig, "SELECT erase_receipt_json FROM optional_migrations WHERE id='" + done['id'] + "'")
        third_error = None
        try:
            RM.remove(rig, erase=True)
        except Exception as exc:
            third_error = type(exc).__name__ + ': ' + str(exc)
        third = latest_op(rig)
        names = listing()
        empty = {n: len(v) for n, v in names.items()}
        rig.install(enable_harness=True)
        rig.compose('exec', '-T', 'admin_ui', 'python', '/fixture/seed.py')
        rig.wait(lambda: RM.summary(rig)['connection']['status'] == 'online', timeout=120)
        rig.scenario('answer')
        checks = {
            'interrupted_after_verified_stop': hit and 'synthetic interruption' in first and mid['container']['status'] == 'exited'
                                               and mid['op']['removal_phase'] == 'stopped' and mid['op']['state'] != 'completed' and bool(mid['keys']),
            'rerun_completes_same_operation': second_error is None and done['id'] == mid['op']['id'] and done['state'] == 'completed'
                                              and done['authoritative'] == 'removed:erased' and bool(json.loads(receipt['erase_receipt_json'] or '{}').get('deleted')),
            'third_run_is_a_no_op': third_error is None and third == done,
            'optional_stores_empty': set(empty.values()) == {0},
            'draft_lapsed': intent(rig, ident) is None,
            'fresh_install_serves': R.one(rig, 'SELECT install_id FROM bot_install')['install_id'] != install,
        }
        return verdict(checks, first=first, mid={k: v for k, v in mid.items() if k != 'keys'}, second_error=second_error,
                       done=done, third_error=third_error, stores=empty, stores_after_second_run=after_second, stores_after_third_run=names,
                       receipt=json.loads(receipt['erase_receipt_json'] or '{}'))

    run.row('J8', j8)
    run.row('J9erase', j9erase)


# ---------------------------------------------------------------- J11 legacy cohort

def legacy_kept_outcome(*, phase, previous_image, candidate_image, image_before, image_after,
                        same_container, transport_reset, replies, expired_text, intent_state,
                        done, confirmed, effect_matches, effect_unchanged):
    """Only the old-image Core-only leg may record a proved native-cache expiry."""
    if intent_state == 'done' and done == confirmed == 1 and effect_matches and expired_text not in replies:
        return 'executed_once'
    if (phase == 'old_image_core_only_upgrade' and previous_image != candidate_image
            and image_before == image_after == previous_image and same_container and transport_reset
            and replies == [expired_text] and intent_state == 'draft' and done == confirmed == 0
            and effect_unchanged):
        return 'expired_old_transport'
    return None


def legacy_group(rig, run, prev_source):
    current = copy.deepcopy(rig.config)

    def with_source(config, source):
        config = copy.deepcopy(config)
        for service in config['services'].values():
            for mount in service.get('volumes', []):
                if mount['type'] == 'bind' and mount['target'] == '/source':
                    mount['source'] = str(source)
        return config

    previous = with_source(current, prev_source)
    prev_ids = {name: rig.docker('image', 'inspect', '--format', '{{.Id}}', tag) for name, tag in (('admin', PREV_ADMIN), ('package', PREV_PACKAGE))}
    for name in ('admin_ui', 'engine'):
        previous['services'][name]['image'] = prev_ids['admin']
    previous['services']['ava_bot']['image'] = prev_ids['package']
    rig.config = previous
    rig.save_config()
    rig.record('legacy-images', prev_ids)
    state = {}

    def j11():
        rig.prepare()
        rig.install(enable_harness=True)
        rig.scenario('answer')
        R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
        state['schema_before'] = rig.query('PRAGMA user_version')[0]
        for room in (10801, 10802, 10803):
            K(rig, 'j11-link-' + str(room), 'link', str(room))
        inputs = toggle(rig)
        K(rig, 'j11-action-card', 'card', '10801', 'agent.set_enabled', json.dumps(inputs), 'j11a')
        action_id = draft_id(rig, 10801)
        p = K(rig, 'j11-proposal', 'proposal', '10802', 'synthetic_primary', 'Synthetic hello J11 legacy pending.')
        K(rig, 'j11-privacy', 'proposal_privacy', '10802')
        K(rig, 'j11-proposal-card', 'card', '10802', 'proposal.apply', json.dumps({'id': p['id']}), 'j11p')
        K(rig, 'j11-kept-card', 'card', '10803', 'agent.set_enabled', json.dumps(inputs), 'j11k')
        kept_id = draft_id(rig, 10803)
        state['legacy'] = {'action': action_id, 'proposal': p['id'], 'kept': kept_id,
                           'proposal_before': pstate(rig, 'j11-proposal-before', p['id']),
                           'turns': {k: turn_of(rig, v) for k, v in (('action', action_id), ('proposal', p['id']), ('kept', kept_id))}}
        package_before = R.container(rig, 'ava_bot')
        boots_before = boots(rig)
        peers_before_core = R.peer_state(rig)
        image_before_core = rig.docker('inspect', '--format', '{{.Image}}', package_before['id'])
        # Step 1: Core (Admin and its fake engine) moves to the candidate; the old package keeps its boot.
        upgraded = with_source(rig.config, SOURCE)
        for name in ('admin_ui', 'engine'):
            upgraded['services'][name]['image'] = current['services']['admin_ui']['image']
        rig.config = upgraded
        rig.save_config()
        core_upgrade_at = time.time()
        rig.compose('up', '-d', '--no-deps', '--force-recreate', '--pull', 'never', 'admin_ui', 'engine')
        rig.wait(lambda: R.core_health(rig), timeout=90)
        schema_after_core = rig.query('PRAGMA user_version')[0]
        captured = {'cards': rig.query('SELECT turn_id,item,channel,consumed FROM agent_legacy_cards ORDER BY turn_id'),
                    'native': rig.query('SELECT item,action,channel,consumed FROM agent_legacy_native_cards ORDER BY item')}
        time.sleep(POLL_SECONDS * 2 + 5)  # two periodic Health reports from the unchanged package boot
        no_change = {'boots': boots(rig), 'package': R.container(rig, 'ava_bot'), 'kept': intent(rig, kept_id),
                     'kept_receipts': receipts(rig, kept_id)}
        peers_after_core = R.peer_state(rig)
        polls_before = peers_before_core.get('poll_requests', [])
        polls_after = [v for v in peers_after_core.get('poll_requests', []) if v['received'] >= core_upgrade_at]
        transport_evidence = {'positive_offset_before': any(v['offset'] > 0 for v in polls_before),
                              'zero_offset_after': any(v['offset'] == 0 for v in polls_after),
                              'polls_after_core': polls_after,
                              'slack_socket_events_after': [v for v in peers_after_core.get('socket_log', []) if v['at'] >= core_upgrade_at]}
        image_after_core = rig.docker('inspect', '--format', '{{.Image}}', no_change['package']['id'])
        effect_before_tap = active(rig)
        t = time.time()
        K(rig, 'j11-kept-tap', 'tap', 'j11k')
        kept_reply = wait_text(rig, 10803, t, lambda text: text == EXPIRED or 'AVA confirmed' in text, timeout=30)
        time.sleep(5)
        kept_after_tap = intent(rig, kept_id)
        kept_replies = room_texts(rig, 10803, t)
        kept_done = done_count(rig, 10803)
        kept_confirmed = confirmed(rig, 10803, t)
        effect_after_tap = active(rig)
        kept_outcome = legacy_kept_outcome(
            phase='old_image_core_only_upgrade', previous_image=prev_ids['package'],
            candidate_image=current['services']['ava_bot']['image'], image_before=image_before_core,
            image_after=image_after_core,
            same_container=all(package_before[k] == no_change['package'][k] for k in ('id','started_at','restarts')),
            transport_reset=transport_evidence['positive_offset_before'] and transport_evidence['zero_offset_after'],
            replies=kept_replies, expired_text=EXPIRED, intent_state=kept_after_tap['state'] if kept_after_tap else None,
            done=kept_done, confirmed=kept_confirmed,
            effect_matches=effect_after_tap == inputs['enabled'], effect_unchanged=effect_after_tap == effect_before_tap)
        kept_observation = {'phase':'old_image_core_only_upgrade', 'outcome':kept_outcome, 'reply':kept_reply, 'replies':kept_replies,
                            'done':kept_done, 'confirmations':kept_confirmed,
                            'effect_before':effect_before_tap, 'effect_after':effect_after_tap,
                            'intent_after_tap':kept_after_tap, 'transport_reset_evidence':transport_evidence,
                            'image_before':image_before_core, 'image_after':image_after_core,
                            'expected_previous_image':prev_ids['package'], 'candidate_image':current['services']['ava_bot']['image']}
        # Step 2: the optional package refresh to the candidate (first package restart).
        upgraded = copy.deepcopy(rig.config)
        upgraded['services']['ava_bot']['image'] = current['services']['ava_bot']['image']
        rig.config = upgraded
        rig.save_config()
        refresh_at = time.time()
        rig.install(enable_harness=True)
        rig.wait(lambda: (lambda b: b if b.get('telegram') and b['telegram']['boot_id'] != boots_before['telegram']['boot_id'] else None)(boots(rig)), timeout=120)
        registered_at = time.time()
        settled = {k: rig.wait(lambda v=v: (lambda tt: tt if tt['state'] != 'awaiting' else None)(turn(rig, v['turn_id'])), timeout=60)
                   for k, v in state['legacy']['turns'].items() if k != 'kept'}
        settled_at = time.time()
        package_after = R.container(rig, 'ava_bot')
        bot_health = rig.wait(lambda: (lambda r: r if json.loads(r['health'] or '{}').get('state') == 'ready' and r['last_seen_at'] > refresh_at else None)(
            R.one(rig, 'SELECT health,last_seen_at FROM bot_install')), timeout=90)
        consumed = {'cards': rig.query('SELECT turn_id,item,channel,consumed FROM agent_legacy_cards ORDER BY turn_id'),
                    'native': rig.query('SELECT item,action,channel,consumed FROM agent_legacy_native_cards ORDER BY item')}
        proposal_after = pstate(rig, 'j11-proposal-after', p['id'])
        t = time.time()
        K(rig, 'j11-old-action-tap', 'tap', 'j11a')
        action_reply = wait_text(rig, 10801, t, EXPIRED, timeout=20)
        t = time.time()
        K(rig, 'j11-old-proposal-tap', 'tap', 'j11p', 'apply')
        proposal_reply = wait_text(rig, 10802, t, EXPIRED, timeout=20)
        new_answer = R.ask(rig, 'j11-chat-free', 10801, 'Synthetic J11 new message after the package refresh', timeout=60)
        # Step 3: schema-48 cards and a second Core restart (the migration is not re-run).
        K(rig, 'j11-link-n', 'link', '10804')
        inputs2 = toggle(rig)
        K(rig, 'j11-new-card', 'card', '10804', 'agent.set_enabled', json.dumps(inputs2), 'j11n')
        new_id = draft_id(rig, 10804)
        rig.compose('restart', '-t', '20', 'admin_ui')
        rig.wait(lambda: R.core_health(rig), timeout=90)
        time.sleep(POLL_SECONDS + 5)
        after_core_restart = {'legacy': {'cards': rig.query('SELECT turn_id,item,channel,consumed FROM agent_legacy_cards ORDER BY turn_id'),
                                         'native': rig.query('SELECT item,action,channel,consumed FROM agent_legacy_native_cards ORDER BY item')},
                              'new_intent': intent(rig, new_id), 'new_receipts': receipts(rig, new_id)}
        t = time.time()
        K(rig, 'j11-new-tap', 'tap', 'j11n')
        rig.wait(lambda: intent(rig, new_id)['state'] == 'done' and active(rig) == inputs2['enabled'], timeout=30)
        rig.wait(lambda: confirmed(rig, 10804, t) >= 1, timeout=30)
        time.sleep(5)
        new_once = done_count(rig, 10804) == 1 and confirmed(rig, 10804, t) == 1
        # Step 4: a second package restart; legacy capture is not re-applied.
        K(rig, 'j11-link-m', 'link', '10805')
        K(rig, 'j11-second-card', 'card', '10805', 'agent.set_enabled', json.dumps(toggle(rig)), 'j11m')
        second_id = draft_id(rig, 10805)
        restart2 = package_restart(rig)
        time.sleep(5)
        after_second = {'legacy': {'cards': rig.query('SELECT turn_id,item,channel,consumed FROM agent_legacy_cards ORDER BY turn_id'),
                                   'native': rig.query('SELECT item,action,channel,consumed FROM agent_legacy_native_cards ORDER BY item')},
                        'schema48_card_from_previous_boot': intent(rig, second_id),
                        'schema48_receipts': receipts(rig, second_id),
                        'proposal': pstate(rig, 'j11-proposal-final', p['id'])['state']}
        checks = {
            'previous_schema_47': state['schema_before']['user_version'] == 47,
            'core_upgrade_to_48': schema_after_core['user_version'] == 48,
            'legacy_cohort_captured': any(c['item'] == action_id for c in captured['cards']) and any(c['item'] == p['id'] for c in captured['cards'] + captured['native']),
            'old_image_core_only_card_has_one_recorded_outcome': no_change['boots']['telegram']['boot_id'] == boots_before['telegram']['boot_id']
                                                              and no_change['kept']['state'] == 'draft' and kept_outcome is not None,
            'package_boots_on_populated_previous_store': package_after['id'] != package_before['id'] and bot_health is not None,
            'first_package_restart_frees_chat': all(v['state'] != 'awaiting' for v in settled.values())
                                                and settled_at - registered_at <= POLL_SECONDS and new_answer['reply']['body']['text'] == ANSWER,
            'legacy_action_draft_lapsed': intent(rig, action_id) is None and action_reply['text'] == EXPIRED and done_count(rig, 10801) == 0,
            'legacy_proposal_pending_with_history': proposal_after['state'] == 'pending'
                                                    and proposal_after['proposal'] == state['legacy']['proposal_before']['proposal']
                                                    and proposal_reply['text'] == EXPIRED,
            'legacy_cohort_consumed_once': all(c['consumed'] == 1 for c in consumed['cards'] + consumed['native'] if c['channel'] == 'telegram'),
            'core_restart_does_not_touch_schema48_card': after_core_restart['legacy'] == consumed and after_core_restart['new_intent']['state'] == 'draft'
                                                         and all(r['used'] == 0 for r in after_core_restart['new_receipts']) and new_once,
            'second_package_restart_does_not_rerun_legacy_cohort': after_second['legacy'] == consumed and after_second['proposal'] == 'pending',
        }
        return verdict(checks, schema_before=state['schema_before'], schema_after_core=schema_after_core, captured=captured,
                       no_boot_change=no_change, old_image_core_only_kept_card=kept_observation, consumed=consumed, settled=settled,
                       first_restart_settled_after_registration_s=round(settled_at - registered_at, 2),
                       first_restart_settled_after_refresh_start_s=round(settled_at - refresh_at, 2),
                       package_before=package_before, package_after=package_after, bot_health=bot_health,
                       action_reply=action_reply, proposal_reply=proposal_reply, proposal_after=proposal_after['state'],
                       after_core_restart=after_core_restart, second_restart=restart2, after_second=after_second,
                       note='schema-48 card minted before the second package restart follows the normal previous-boot rule; recorded, not a check')

    run.row('J11', j11)


# ---------------------------------------------------------------- existing gate rows

def gate_group(rig, run):
    def fresh():
        R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def d4telegram():
        fresh()
        rig.scenario('combined_prepare')
        rig.scenario('combined_result_prepare')
        rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-pause-delivery').touch()")
        rig.scenario('combined_result_confirm')
        rig.scenario('combined_queue_start')
        rig.compose('stop', '-t', '20', 'ava_bot')
        rig.scenario('combined_release')
        start = time.monotonic()
        rig.compose('start', 'ava_bot')
        rig.wait(lambda: rig.query('SELECT health FROM agent_install')[0]['health'] == 'bootstrapped')
        restart = time.monotonic() - start
        fin = rig.scenario('combined_finish')[-1]
        return {'result': fin['result'], 'layer': 'compose', 'restart_seconds': restart, 'finish': fin}

    def flow1():
        fresh()
        bot = R.container(rig, 'ava_bot')
        admin = R.container(rig, 'admin_ui')
        prepared = R.scenario(rig, 'flow1-prepare', 'restart_prepare')
        R.scenario(rig, 'flow1-confirm', 'restart_confirm')
        confirmed_at = time.time()
        rig.wait(lambda: R.container(rig, 'admin_ui')['started_at'] != admin['started_at'], timeout=180)
        restarted = time.time() - confirmed_at
        rig.wait(lambda: R.core_health(rig), timeout=90)
        fin = R.scenario(rig, 'flow1-finish', 'restart_finish')
        return {'result': fin['result'], 'layer': 'compose', 'card': prepared['card']['body']['text'],
                'outcome': fin['outcome']['body']['text'], 'core_intent_state': fin['core_intent']['state'],
                'core_intent_result': fin['core_intent']['result'], 'admin_restarted_after_confirm_s': restarted,
                'package_before': bot, 'package_after': R.container(rig, 'ava_bot')}

    run.row('D4telegram', d4telegram)
    fresh()
    run.row('D4slack', lambda: R.ROWS['D4slack'](rig))
    run.row('flow1', flow1)
    fresh()
    run.row('flow6', lambda: R.ROWS['flow6'](rig))


def k_group(rig, run):
    rig.scenario('native_channels')
    env = dict(os.environ)
    log = rig.directory / 'k-rows.log'
    with open(log, 'w') as out:
        code = subprocess.run([sys.executable, str(FIX / 'rows.py'), '--directory', str(rig.directory), 'K1', 'K2', 'K3', 'K4', 'K5'],
                              cwd=FIX, env=env, stdout=out, stderr=subprocess.STDOUT).returncode
    for name in ('K1', 'K2', 'K3', 'K4', 'K5'):
        path = rig.directory / ('row-' + name + '.json')
        run.results[name] = json.loads(path.read_text())['result'] if path.exists() else 'not_run'
    run.results['rows_exit'] = code


GROUPS = {'restart': restart_group, 'boot': boot_group, 'keep': keep_group, 'erase': erase_group,
          'gate': gate_group, 'k': k_group}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', choices=sorted(GROUPS) + ['legacy'])
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--previous-source', type=Path)
    parser.add_argument('--keep', action='store_true')
    args = parser.parse_args()
    started = time.time()
    rig = Rig(args.directory, ADMIN, PACKAGE, prefix=args.prefix)
    run = Runner(rig)
    print('rig', rig.project, flush=True)
    try:
        if args.group == 'legacy':
            legacy_group(rig, run, args.previous_source.resolve())
        else:
            rig.prepare()
            rig.install(enable_harness=True)
            rig.scenario('answer')
            print('ready', round(time.time() - started, 1), flush=True)
            GROUPS[args.group](rig, run)
    finally:
        try:
            rig.capture()
        except Exception as exc:
            print('capture failed', exc, flush=True)
        clean = all(v == 'pass' for k, v in run.results.items() if k != 'rows_exit') and run.results
        summary = {'project': rig.project, 'results': run.results, 'seconds': round(time.time() - started, 1),
                   'kept': bool(args.keep or not clean)}
        rig.record('group-' + args.group, summary)
        print(json.dumps(summary), flush=True)
        if not summary['kept']:
            rig.cleanup()


if __name__ == '__main__':
    main()

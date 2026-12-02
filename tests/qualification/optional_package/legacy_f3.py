"""F3/G1 on the real preceding images: forward, drained and forced copy-back, rollback-then-retry.

Synthetic data only. Writes one JSON receipt per step; nothing here is a gate pass by
itself (``complete_gate`` reads explicit row results).
"""
import argparse
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import threading
import time

from legacy import preceding_config
from rows import ANSWER, ask, control, scenario, texts
from run import Rig, SOURCE
sys.path.insert(0, str(SOURCE / 'scripts'))
from optional_capture import capture_before_checkout

HARNESS_DB = '/var/lib/ava-bot/harness/agent.db'


def harness_turns(rig):
    code = ("import json,sqlite3;d=sqlite3.connect('file:" + HARNESS_DB + "?mode=ro',uri=True);"
            "print(json.dumps({'user_version':d.execute('PRAGMA user_version').fetchone()[0],"
            "'turns':[list(r) for r in d.execute('SELECT turn_id,state FROM turn_state ORDER BY rowid')]}))")
    return json.loads(rig.exec('ava_bot', code))


def legacy_turns(rig):
    code = ("import json,sqlite3,glob;p=glob.glob('/var/lib/ava-agent/**/agent.db',recursive=True)[0];d=sqlite3.connect('file:'+p+'?mode=ro',uri=True);"
            "print(json.dumps({'path':p,'user_version':d.execute('PRAGMA user_version').fetchone()[0],"
            "'turns':[list(r) for r in d.execute('SELECT turn_id,state FROM turn_state ORDER BY rowid')]}))")
    return json.loads(rig.exec('ava_agent', code))


def install(rig, label, **kwargs):
    err = io.StringIO()
    started = time.time()
    try:
        with contextlib.redirect_stderr(err):
            rig.install(**kwargs)
        ok, error = True, None
    except Exception as exc:  # recorded, never retried
        ok, error = False, type(exc).__name__ + ': ' + str(exc)
    rig.record('install-' + label, {'ok': ok, 'error': error, 'seconds': time.time() - started,
                                    'operator_stderr': err.getvalue().splitlines(), 'kwargs': kwargs})
    if not ok:
        raise RuntimeError(label + ' failed: ' + str(error))
    return err.getvalue()


def intents(rig, room):
    return rig.query("SELECT id,state,name FROM chat_action_intents WHERE room='" + str(room) + "' ORDER BY created")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--admin-image', required=True)
    parser.add_argument('--package-image', required=True)
    parser.add_argument('--legacy-bot-image', required=True)
    parser.add_argument('--legacy-agent-image', required=True)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--g1-only', action='store_true', help='stop after the package previous-store boot')
    args = parser.parse_args()
    rig = Rig(args.directory, args.admin_image, args.package_image, prefix=args.prefix)
    current = copy.deepcopy(rig.config)
    old = [rig.docker('image', 'inspect', '--format', '{{.Id}}', n) for n in (args.legacy_bot_image, args.legacy_agent_image)]
    rig.record('preceding-images', {'bot': old[0], 'agent': old[1]})
    rig.config = preceding_config(current, *old)
    rig.save_config()
    rows = {}
    try:
        rig.prepare()
        rig.compose('start', 'ava_bot', 'ava_agent')
        rig.wait(lambda: rig.query("SELECT 1 FROM agent_install WHERE health='bootstrapped'")
                 and rig.query('SELECT 1 FROM bot_install WHERE last_seen_at IS NOT NULL'))
        rig.scenario('answer')
        pre_legacy = legacy_turns(rig)
        assert capture_before_checkout(rig.directory, ['compose', '-f', str(rig.compose_path)])
        identity = rig.query('SELECT install_id,first_connected_at FROM bot_install')
        rig.record('before-forward', {'bot': identity, 'legacy_store': pre_legacy})

        # G1: the package boots on the previous (legacy) store and reaches current state.
        rig.config = current
        rig.save_config()
        install(rig, 'forward-1')
        harness = harness_turns(rig)
        agent = rig.query('SELECT health,generation FROM agent_install')[0]
        answered = ask(rig, 'g1-answer', 10001, 'G1 package on the previous store')
        copied = {t[0] for t in pre_legacy['turns']} <= {t[0] for t in harness['turns']}
        rows['G1-package-previous-store'] = {'result': 'pass' if (copied and agent['health'] == 'bootstrapped'
            and answered['reply']['body']['text'] == ANSWER and rig.query('SELECT install_id,first_connected_at FROM bot_install') == identity) else 'fail',
            'layer': 'image', 'harness_store': harness, 'legacy_turns_copied': copied, 'agent': agent,
            'answer_agent_lane': answered['agent_lane']}
        rig.record('row-G1-package-previous-store', rows['G1-package-previous-store'])
        if args.g1_only:
            return

        # Post-migration state: a completed action with an undelivered result, a queued approval.
        scenario(rig, 'f3-result-prepare', 'combined_result_prepare')
        rig.exec('ava_bot', "from pathlib import Path;Path('/tmp/qualification-pause-delivery').touch()")
        scenario(rig, 'f3-result-due', 'combined_result_confirm')
        result = json.loads(rig.exec('admin_ui', "print(open('/app/project/combined-result.synthetic.json').read())"))
        scenario(rig, 'f3-pending-card', 'combined_prepare')
        pending = json.loads(rig.exec('admin_ui', "print(open('/app/project/combined.synthetic.json').read())"))
        # A turn still running when the drain starts; the drain must wait for it.
        drain_room = 10191
        ask(rig, 'f3-drain-link', drain_room, 'F3 warmup', timeout=120)
        control(rig, mode='answer', completion_delay=15)
        drain_sent = time.time()
        from rows import telegram
        telegram(rig, drain_room, 'F3 turn running when the drain starts')
        rig.wait(lambda: rig.query("SELECT 1 FROM agent_turns WHERE state IN ('accepted','running')"), timeout=30)
        before_back = {'result_intents': intents(rig, result['room']), 'pending_intents': intents(rig, pending['room']),
                       'harness_store': harness_turns(rig)}
        drained_stderr = install(rig, 'back-drained', back=True)
        control(rig, completion_delay=0)
        journal = rig.query('SELECT id,direction,epoch,authoritative,state FROM optional_migrations ORDER BY epoch')
        after_back_legacy = legacy_turns(rig)
        drain_answers = [m for m in texts(rig, drain_room, drain_sent) if m['body'].get('text') == ANSWER]
        result_deliveries = rig.wait(lambda: [m for m in texts(rig, result['room'], result['at'])
                                              if m['body'].get('text') == result['outbox']['text']], timeout=90)
        time.sleep(20)
        result_deliveries = [m for m in texts(rig, result['room'], result['at']) if m['body'].get('text') == result['outbox']['text']]
        # The pre-rollback card under the old bot: nothing executes.
        tapped = time.time()
        rig.exec('admin_ui', 'import sys;sys.argv=["x"];sys.path.insert(0,"/fixture");import json,scenario;'
                 's=json.load(open("/app/project/combined.synthetic.json"));scenario.confirm(s["card"],s["room"])')
        time.sleep(20)
        after_tap = intents(rig, pending['room'])
        legacy_answer = ask(rig, 'f3-legacy-answer', 10001, 'F3 turn under the old agent after copy-back', timeout=90)
        drained = {'operator_stderr': drained_stderr.splitlines(), 'journal': journal,
                   'drain_turn_answers': len(drain_answers), 'result_deliveries': len(result_deliveries),
                   'result_intents_after': intents(rig, result['room']), 'pending_intents_after_tap': after_tap,
                   'pending_reply_after_tap': [m['body'].get('text') for m in texts(rig, pending['room'], tapped)],
                   'legacy_store_after_back': after_back_legacy, 'legacy_answer': legacy_answer['reply']['body']['text'],
                   'identity_unchanged': rig.query('SELECT install_id,first_connected_at FROM bot_install') == identity,
                   'draining': rig.query('SELECT draining FROM agent_install')[0]['draining']}
        drained['before'] = before_back
        rig.record('f3-drained', drained)

        # Rollback-then-retry: the old agent's newer turn must survive the next forward run.
        newer = {t[0] for t in legacy_turns(rig)['turns']}
        retry_stderr = install(rig, 'forward-retry')
        retried = harness_turns(rig)
        retry_answer = ask(rig, 'f3-retry-answer', 10001, 'F3 after rollback then retry')
        retry = {'operator_stderr': retry_stderr.splitlines(), 'legacy_turns_present': newer <= {t[0] for t in retried['turns']},
                 'journal': rig.query('SELECT id,direction,epoch,authoritative,state FROM optional_migrations ORDER BY epoch'),
                 'answer': retry_answer['reply']['body']['text']}
        rig.record('f3-retry', retry)

        # Forced: an approved non-deferred action whose verification round is still running.
        scenario(rig, 'f3-forced-prepare', 'combined_result_prepare')
        forced_state = json.loads(rig.exec('admin_ui', "print(open('/app/project/combined-result.synthetic.json').read())"))
        control(rig, completion_delay=25)
        forced_at = time.time()
        rig.exec('admin_ui', 'import sys;sys.argv=["x"];sys.path.insert(0,"/fixture");import json,scenario;'
                 's=json.load(open("/app/project/combined-result.synthetic.json"));scenario.confirm(s["card"],s["room"])')
        rig.wait(lambda: [r for r in intents(rig, forced_state['room']) if r['state'] == 'done'], timeout=60)
        forced_stderr = install(rig, 'back-forced', back=True, force=True)
        control(rig, completion_delay=0)
        time.sleep(90)
        forced = {'operator_stderr': forced_stderr.splitlines(), 'intents': intents(rig, forced_state['room']),
                  'room_texts': [m['body'].get('text') for m in texts(rig, forced_state['room'], forced_at)],
                  'legacy_store': legacy_turns(rig),
                  'journal': rig.query('SELECT id,direction,epoch,authoritative,state FROM optional_migrations ORDER BY epoch'),
                  'identity_unchanged': rig.query('SELECT install_id,first_connected_at FROM bot_install') == identity}
        rig.record('f3-forced', forced)
        executed_once = lambda rows_: sum(r['state'] == 'done' for r in rows_) == 1
        ok = (drained['drain_turn_answers'] == 1 and drained['result_deliveries'] == 1 and executed_once(drained['result_intents_after'])
              and all(r['state'] != 'done' for r in after_tap) and drained['identity_unchanged'] and drained['draining'] == 0
              and drained['legacy_answer'] == ANSWER and retry['legacy_turns_present'] and retry['answer'] == ANSWER
              and executed_once(forced['intents']) and forced['identity_unchanged']
              and any('Forced copy' in line for line in forced['operator_stderr']))
        rows['F3'] = {'result': 'pass' if ok else 'fail', 'layer': 'compose',
                      'not_exercised': ['proposal outcome across rollback', 'unknown external effect'],
                      'note': 'pass here covers the exercised cases only; the row stays open until the unexercised cases run'}
        if rows['F3']['not_exercised']:
            rows['F3']['result'] = 'not_run' if ok else 'fail'
        rig.record('row-F3', rows['F3'])
    finally:
        rig.capture()
    print(json.dumps({k: v['result'] for k, v in rows.items()}))


if __name__ == '__main__':
    main()

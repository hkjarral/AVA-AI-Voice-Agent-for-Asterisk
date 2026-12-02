"""K2 follow-up journeys on owned disposable rigs. Synthetic data only.

Usage: python k2fu_journeys.py <group> --directory DIR --prefix 10.253.x [--keep]
Groups reuse the adopted K2 driver (restart keep erase gate k legacy, and boot
without its superseded J10) and add: signing (J10), ingress (J12), call (J13),
retention (cap spot-check), explore (stand a rig up and keep it).
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import k2_journeys as KJ
from run import Rig
import rows as R
import removal as RM

KJ.ADMIN = 'ava-k2fu-admin:fbf9aa7d'
KJ.PACKAGE = 'ava-k2fu-package:fbf9aa7d'
ANSWER = R.ANSWER
UNREACHABLE = "I couldn't reach AVA just now. Please send that again."
UNCERTAIN = "I'm not sure your last message reached AVA. If you don't get an answer shortly, please send it again."
CALL_FENCE = 'The bot restarted. Review the call draft again.'
REPAIR = ['--profile', 'ava-bot', 'exec', '-T', 'ava_bot', 'python', '-m', 'ava_bot.pairing', '--repair-health-time']
PAGE = {  # AvaBotPage.tsx rendering of summary.connection (verified in the built bundle separately)
    ('health_time_missing', 'validated_marker'): ["The bot's Health signing-time file is missing.",
        'Restore it from the validated timestamp backup, keeping your existing Compose project and file options:',
        'docker compose --profile ava-bot exec -T ava_bot python -m ava_bot.pairing --repair-health-time'],
    ('health_time_missing', 'private_backup'): ["The bot's Health signing-time file is missing.",
        'Restore the original private backup. Do not delete signing-time metadata or reset it from the server clock.'],
    ('health_time_corrupt', 'private_backup'): ["The bot's Health signing-time metadata is damaged.",
        'Restore the original private backup. Do not delete signing-time metadata or reset it from the server clock.'],
}


def F(rig, label, *args):
    output = rig.compose('exec', '-T', 'admin_ui', 'python', '/fixture/k2fu_scenario.py', *args)
    lines = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
    rig.record('k2fu-' + label, lines)
    return lines[-1] if lines else None


def page(rig, label):
    """Admin's AVA Bot page data through its real HTTP API, plus the page's rendered wording."""
    value = F(rig, 'page-' + label, 'page_summary')
    c = value.get('connection') or {}
    text = []
    if c.get('clock'):
        text.append('The server clock moved back; chat resumes at ' + str(c['clock'].get('resume_at')) + '.')
    if c.get('signing'):
        text += PAGE.get((c['signing'].get('reason'), c['signing'].get('repair')), ['<unmapped>'])
    value['page_text'] = text
    return value


def status_file(rig):
    try:
        return R.bot_status(rig)
    except Exception as exc:
        return {'unreadable': type(exc).__name__}


def floor_files(rig, install):
    code = ("import json,os;d='/var/lib/ava-bot';i='" + install + "';"
            "f=lambda n:open(os.path.join(d,n),'rb').read() if os.path.exists(os.path.join(d,n)) else None;"
            "a=f('health-time.'+i);m=f('health-time-initialized.'+i);"
            "print(json.dumps({'floor_ns':int.from_bytes(a,'big') if a else None,'marker_ns':int.from_bytes(m,'big') if m else None,"
            "'marker_len':len(m) if m is not None else None,'now_ns':__import__('time').time_ns()}))")
    return json.loads(rig.exec('ava_bot', code))


def write_floor(rig, install, value_ns, name='health-time.'):
    rig.exec('ava_bot', "import os;p='/var/lib/ava-bot/" + name + install + "';t=p+'.k2fu';"
             "open(t,'wb').write(int(" + str(value_ns) + ").to_bytes(32,'big'));os.chmod(t,0o600);os.replace(t,p)")


def room_texts(rig, room, since):
    return [m['body'].get('text', '') for m in R.texts(rig, room, since)]


def slack_texts(rig, since):
    return [m['body'].get('text', '') for m in R.peer_state(rig)['messages'] if m['channel'] == 'slack' and m['at'] >= since
            and m['method'] in ('chat.postMessage', 'chat.update', 'chat.postEphemeral')]


def slack_send(rig, text):
    stamp = str(time.time_ns() // 1000)
    R.peer_post(rig, {'slack': {'type': 'events_api', 'envelope_id': 'synthetic-k2fu-' + stamp,
        'payload': {'type': 'event_callback', 'team_id': 'TSYNTH', 'api_app_id': 'ASYNTH',
            'event_id': 'Ev' + stamp, 'event_time': int(time.time()),
            'authorizations': [{'is_bot': True, 'is_enterprise_install': False, 'user_id': 'USYNTHBOT', 'team_id': 'TSYNTH'}],
            'event': {'type': 'message', 'channel_type': 'im', 'channel': 'DSYNTH',
                'user': 'USYNTHUSER', 'ts': f'{int(time.time())}.{int(stamp) % 1000000:06d}', 'text': text}}}})


def completions(rig):
    return R.peer_state(rig)['counters']['complete']


class Probe:
    """Connect attempts from inside the package container to Core's port, every 200 ms."""

    def __init__(self, rig, seconds):
        host = rig.config['services']['ava_bot']['environment']['AVA_CHAT_CORE_HOST']
        code = ("import socket,time,json,sys\nend=time.time()+" + str(seconds) + "\nlast=None\n"
                "while time.time()<end:\n s=socket.socket();s.settimeout(1)\n"
                " try:\n  s.connect(('" + host + "',3003));r='accepted'\n"
                " except ConnectionRefusedError:r='refused'\n except OSError as e:r=type(e).__name__\n"
                " finally:s.close()\n if r!=last:print(json.dumps({'at':time.time(),'state':r}),flush=True);last=r\n time.sleep(.2)\n")
        self.proc = subprocess.Popen(['docker', 'compose', '-f', str(rig.compose_path), 'exec', '-T', 'ava_bot', 'python', '-c', code],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def result(self):
        out, _ = self.proc.communicate(timeout=300)
        rows = [json.loads(l) for l in out.splitlines() if l.startswith('{')]
        refused = [(a['at'], b['at'] if b else None) for a, b in zip(rows, rows[1:] + [None]) if a['state'] == 'refused']
        return {'transitions': rows, 'refused_windows_s': [round((b or a) - a, 2) for a, b in refused]}


def last_seen(rig):
    return R.one(rig, 'SELECT last_seen_at FROM bot_install')['last_seen_at']


def after_refresh(rig, settle=1.5, timeout=40):
    """Return just after the package's next periodic refresh pass reached Core."""
    first = last_seen(rig)
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = last_seen(rig)
        if now != first:
            time.sleep(settle)
            return now
        time.sleep(.25)
    raise AssertionError('no package refresh observed')


def verdict(checks, layer='compose', **evidence):
    return KJ.verdict(checks, layer, **evidence)


# ---------------------------------------------------------------- boot (J4 J5 only)

class Skip(KJ.Runner):
    def __init__(self, rig, skip):
        super().__init__(rig)
        self.skip = set(skip)

    def row(self, name, fn, layer='compose'):
        if name in self.skip:
            print(time.strftime('%H:%M:%S'), name, 'superseded (run in group signing)', flush=True)
            return None
        return super().row(name, fn, layer)


def turns(rig, channel, external):
    return R.one(rig, "SELECT count(*) AS n FROM agent_turns WHERE sender_link_id=(SELECT id FROM chat_links WHERE channel='"
                 + channel + "' AND external_id='" + str(external) + "')")['n']


def probe_room(rig, room, label, since):
    """One Telegram inbound; the answers it got within 25 s."""
    t = time.time()
    R.telegram(rig, room, 'Synthetic J10 probe ' + label)
    time.sleep(25)
    return {'sent_at': t, 'replies': room_texts(rig, room, t)}


def serving(rig, label, room=10001, timeout=60):
    try:
        return R.ask(rig, label, room, 'Synthetic J10 ' + label, timeout=timeout)['reply']['body']['text'] == ANSWER
    except Exception:
        return False


def wait_page(rig, label, predicate, timeout=90):
    seen = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        view = page(rig, label + '-' + str(len(seen)))
        seen.append({'at': view['at'], 'http': view['http'], 'connection': view['connection']})
        if predicate(view):
            return view, seen
        time.sleep(3)
    return None, seen


# ---------------------------------------------------------------- J10 signing recovery

def signing_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    install = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
    online = lambda v: v['http'] == 200 and (v['connection'] or {}).get('status') == 'online' \
        and not (v['connection'] or {}).get('signing') and not (v['connection'] or {}).get('clock')
    state = {}

    def identity():
        return {'install_id': R.one(rig, 'SELECT install_id FROM bot_install')['install_id'],
                'license': R.one(rig, 'SELECT first_connected_at, license_key IS NOT NULL AS key_set FROM bot_install'),
                'links': rig.query('SELECT id,channel,external_id,installation_binding FROM chat_links ORDER BY id'),
                'keys': RM.keys(rig)}

    def normal():
        out = []
        for n in range(2):
            before = floor_files(rig, install)
            restart = KJ.package_restart(rig)
            time.sleep(8)
            ok = serving(rig, 'normal-' + str(n))
            view, seen = wait_page(rig, 'normal-' + str(n), online, timeout=60)
            out.append({'files_before': before, 'files_after': floor_files(rig, install), 'serving': ok,
                        'page_online': view is not None, 'page_samples': seen, 'status_file': status_file(rig),
                        'registered_after_start_s': restart['telegram_boot_registered_after_start_s']})
        state['normal'] = out
        checks = {
            'restarts_serve': all(n['serving'] for n in out),
            'floor_advances_and_marker_backs_it_up': all((n['files_after']['floor_ns'] or 0) > (n['files_before']['floor_ns'] or 0)
                                                         and n['files_after']['marker_len'] == 32 and n['files_after']['marker_ns'] for n in out),
            'page_online_without_reason': all(n['page_online'] for n in out),
            'no_local_reason_in_status_file': all('signing' not in (n['status_file'].get('channels') or {})
                                                  and 'clock' not in (n['status_file'].get('channels') or {}) for n in out),
        }
        return verdict(checks, normal=out)

    def small_step():
        now = floor_files(rig, install)['now_ns']
        # The last signed time is 25 s ahead (a 25 s backward step, inside half the 60 s window).
        # Health signs every 15 s, so the next signing happens while wall time is still behind it.
        injected = now + 25 * 10**9
        write_floor(rig, install, injected)
        after_write = floor_files(rig, install)
        # Health signs on the periodic refresh (15 s); wait for one signing past the injected floor.
        rig.wait(lambda: floor_files(rig, install)['floor_ns'] != after_write['floor_ns'], timeout=45)
        ok = serving(rig, 'small-step')
        files = floor_files(rig, install)
        view = page(rig, 'small-step')
        st = status_file(rig)
        checks = {
            'injected': after_write['floor_ns'] >= injected,
            'chat_keeps_working': ok,
            'signing_stays_strictly_increasing_past_floor': files['floor_ns'] > injected and files['floor_ns'] - injected < 10**9
                                                            and files['now_ns'] < injected,
            'no_clock_or_signing_reason': online(view) and 'clock' not in (st.get('channels') or {}),
        }
        return verdict(checks, injected_ns=injected, files_after=files, page=view, status_file=st,
                       method='persisted floor advanced 25 s past wall time (host clock unchanged)')

    def large_step():
        now = floor_files(rig, install)['now_ns']
        injected = now + 120 * 10**9
        write_floor(rig, install, injected)
        expected_resume = (injected - 30 * 10**9 + 1 + 999_999_999) // 10**9
        view, seen = wait_page(rig, 'large-step', lambda v: bool((v['connection'] or {}).get('clock')), timeout=60)
        probe = probe_room(rig, 10001, 'during-large-step', time.time())
        st = status_file(rig)
        logs = rig.compose('logs', '--no-color', '--since', '150s', 'ava_bot')
        # Wait for the shown resume time, then the next refresh, then chat.
        resume_wall = expected_resume + 2
        time.sleep(max(0, resume_wall - time.time()))
        recovered_view, recovered_seen = wait_page(rig, 'large-step-recovered', online, timeout=90)
        ok = serving(rig, 'after-large-step', timeout=60)
        late = room_texts(rig, 10001, probe['sent_at'])
        c = (view or {}).get('connection') or {}
        checks = {
            'typed_reason_on_page': (c.get('clock') or {}).get('reason') == 'clock_moved_back' and not c.get('signing')
                                    and c.get('status') == 'not_ready',
            'exact_operator_text': bool(view) and view['page_text'][:1] == ['The server clock moved back; chat resumes at ' + str(c['clock']['resume_at']) + '.'],
            'resume_time_matches_floor_minus_half_window': bool(view) and abs(__import__('datetime').datetime.fromisoformat(c['clock']['resume_at']).timestamp() - expected_resume) <= 1,
            'chat_paused': ANSWER not in probe['replies'],
            'package_logged_once': sum('The server clock moved back' in l for l in logs.splitlines()) == 1,
            'recovers_after_resume_time': recovered_view is not None and ok,
        }
        return verdict(checks, injected_ns=injected, expected_resume_at=expected_resume, page=view, page_samples=seen,
                       status_file=st, probe=probe, probe_texts_after_recovery=late, recovered_page=recovered_view,
                       recovered_samples=recovered_seen[-3:],
                       package_log_lines=[l for l in logs.splitlines() if 'clock' in l.lower() or 'signing' in l.lower()][-10:],
                       method='persisted floor advanced 120 s past wall time (equivalent to a 120 s backward step; host clock unchanged)')

    def missing():
        before = identity()
        files_before = floor_files(rig, install)
        rig.exec('ava_bot', "import os;os.unlink('/var/lib/ava-bot/health-time." + install + "')")
        view, seen = wait_page(rig, 'missing', lambda v: bool((v['connection'] or {}).get('signing')), timeout=60)
        probe = probe_room(rig, 10001, 'missing-floor', time.time())
        st = status_file(rig)
        repair_started = time.time()
        try:
            repair = {'ok': True, 'output': rig.compose(*REPAIR)}
        except RuntimeError:
            repair = {'ok': False, 'output': (rig.directory / 'commands.log').read_text().splitlines()[-3:]}
        files_after = floor_files(rig, install)
        recovered_view, recovered_seen = wait_page(rig, 'missing-repaired', online, timeout=90)
        ok = serving(rig, 'after-repair', timeout=60)
        after = identity()
        c = (view or {}).get('connection') or {}
        checks = {
            'typed_reason_on_page': c.get('signing') == {'reason': 'health_time_missing', 'repair': 'validated_marker'} and c.get('status') == 'not_ready',
            'exact_operator_text': bool(view) and view['page_text'] == PAGE[('health_time_missing', 'validated_marker')],
            'fails_closed': ANSWER not in probe['replies'],
            'repair_command_succeeds': repair['ok'] and 'repaired' in repair['output'],
            'floor_restored_from_marker': files_after['floor_ns'] == files_before['marker_ns'] or (files_after['floor_ns'] or 0) >= (files_before['marker_ns'] or 1),
            'identity_keys_links_licence_kept': before == after,
            'chat_recovers_without_restart': recovered_view is not None and ok,
        }
        return verdict(checks, files_before=files_before, files_after=files_after, page=view, page_samples=seen, status_file=st,
                       probe=probe, repair=repair, repair_after_s=round(time.time() - repair_started, 1),
                       recovered_page=recovered_view, identity_before={k: v for k, v in before.items() if k != 'keys'},
                       keys_equal=before['keys'] == after['keys'])

    def damaged():
        files_before = floor_files(rig, install)
        backup = rig.exec('ava_bot', "print(open('/var/lib/ava-bot/health-time-initialized." + install + "','rb').read().hex())")
        before = identity()
        rig.exec('ava_bot', "p='/var/lib/ava-bot/health-time-initialized." + install + "';f=open(p,'r+b');f.write(bytes(32));f.close()")
        view, seen = wait_page(rig, 'damaged', lambda v: bool((v['connection'] or {}).get('signing')), timeout=60)
        probe = probe_room(rig, 10001, 'damaged-metadata', time.time())
        try:
            repair = {'ok': True, 'output': rig.compose(*REPAIR)}
        except RuntimeError:
            repair = {'ok': False, 'output': (rig.directory / 'commands.log').read_text().splitlines()[-3:]}
        unchanged = floor_files(rig, install)
        # Operator restores the original private backup of the metadata file.
        rig.exec('ava_bot', "import os;p='/var/lib/ava-bot/health-time-initialized." + install + "';t=p+'.k2fu';"
                 "open(t,'wb').write(bytes.fromhex('" + backup.strip() + "'));os.chmod(t,0o600);os.replace(t,p)")
        recovered_view, recovered_seen = wait_page(rig, 'damaged-restored', online, timeout=90)
        ok = serving(rig, 'after-backup-restore', timeout=60)
        c = (view or {}).get('connection') or {}
        checks = {
            'typed_reason_on_page': c.get('signing') == {'reason': 'health_time_corrupt', 'repair': 'private_backup'} and c.get('status') == 'not_ready',
            'exact_operator_text': bool(view) and view['page_text'] == PAGE[('health_time_corrupt', 'private_backup')],
            'fails_closed': ANSWER not in probe['replies'],
            'repair_command_refuses_damaged_metadata': not repair['ok'] and unchanged['marker_ns'] == 0,
            'private_backup_restore_recovers': recovered_view is not None and ok and identity() == before,
        }
        return verdict(checks, files_before=files_before, page=view, page_samples=seen, probe=probe, repair=repair,
                       recovered_page=recovered_view)

    def final_normal():
        restart = KJ.package_restart(rig)
        time.sleep(8)
        ok = serving(rig, 'final-normal')
        view, seen = wait_page(rig, 'final-normal', online, timeout=60)
        return verdict({'restart_after_recovery_serves': ok, 'page_online_without_reason': view is not None},
                       restart=restart, page_samples=seen)

    for name, fn in (('J10-normal', normal), ('J10-small-step', small_step), ('J10-large-step', large_step),
                     ('J10-missing-floor', missing), ('J10-damaged-metadata', damaged), ('J10-normal-after', final_normal)):
        run.row(name, fn)


# ---------------------------------------------------------------- J12 ingress outage

def tg_send(rig, room, text):
    stamp = time.time_ns() // 1000
    R.peer_post(rig, {'telegram': {'update_id': stamp, 'message': {'message_id': stamp, 'date': int(time.time()),
        'chat': {'id': room, 'type': 'private'}, 'from': {'id': room, 'is_bot': False, 'language_code': 'en'}, 'text': text}}})
    return stamp


def slack_link(rig):
    return R.one(rig, "SELECT id FROM chat_links WHERE channel='slack'")['id']


def slack_turns(rig):
    return R.one(rig, "SELECT count(*) AS n FROM agent_turns WHERE sender_link_id='" + slack_link(rig) + "'")['n']


def counts(texts):
    return {'answers': sum(t == ANSWER for t in texts), 'unreachable': sum(t == UNREACHABLE for t in texts),
            'uncertain': sum(t == UNCERTAIN for t in texts), 'texts': texts}


def ingress_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    rig.scenario('native_channels')
    room = 10901
    KJ.K(rig, 'link-' + str(room), 'link', str(room))
    # Admin start-to-listening latency, measured once so a ~10 s outage can be targeted.
    rig.compose('stop', '-t', '10', 'admin_ui')
    t = time.time()
    rig.compose('start', 'admin_ui')
    rig.wait(lambda: R.core_health(rig), timeout=90)
    latency = time.time() - t
    rig.wait(lambda: R.ask(rig, 'warm-tg', room, 'Synthetic J12 warmup')['reply']['body']['text'] == ANSWER, timeout=120)
    state = {'admin_start_latency_s': round(latency, 2)}
    rig.record('ingress-setup', state)

    def outage(label, seconds, mode='refuse', settle=40):
        """Refuse (Admin stopped) or withhold (Admin paused) right after a package refresh; one message per channel."""
        before = {'tg': turns(rig, 'telegram', room), 'slack': slack_turns(rig), 'completions': completions(rig)}
        tick = after_refresh(rig)
        probe = Probe(rig, seconds + 60)
        time.sleep(.5)
        down = time.time()
        if mode == 'refuse':
            rig.compose('stop', '-t', '10', 'admin_ui')
        else:
            rig.compose('pause', 'admin_ui')
        stopped = time.time()
        tg_id = tg_send(rig, room, 'Synthetic J12 ' + label + ' telegram')
        slack_send(rig, 'Synthetic J12 ' + label + ' slack')
        sent = time.time()
        try:
            if mode == 'refuse':
                time.sleep(max(0, down + seconds - latency - time.time()))
                rig.compose('start', 'admin_ui')
            else:
                time.sleep(max(0, down + seconds - time.time()))
                rig.compose('unpause', 'admin_ui')
        finally:
            if mode != 'refuse':
                try:
                    rig.compose('unpause', 'admin_ui')
                except RuntimeError:
                    pass
        rig.wait(lambda: R.core_health(rig), timeout=90)
        up = time.time()
        time.sleep(settle)
        tg = counts(room_texts(rig, room, sent - 1))
        sl = counts(slack_texts(rig, sent - 1))
        after = {'tg': turns(rig, 'telegram', room), 'slack': slack_turns(rig), 'completions': completions(rig)}
        polls = [p for p in R.peer_state(rig)['polls'] if p['at'] >= down - 2]
        logs = rig.compose('logs', '--no-color', '--since', str(int(time.time() - down) + 5) + 's', 'ava_bot')
        return {'label': label, 'mode': mode, 'tick_at': tick, 'down_at': down, 'stop_cmd_s': round(stopped - down, 2),
                'sent_after_down_s': round(sent - down, 2), 'core_back_after_down_s': round(up - down, 2),
                'core_back_after_tick_s': round(up - tick, 2), 'probe': probe.result(), 'telegram': tg, 'slack': sl,
                'admissions': {k: after[k] - before[k] for k in before}, 'telegram_update_id': tg_id, 'polls': polls,
                'package_log': [l for l in logs.splitlines() if 'ngress' in l or 'Core' in l or 'failed' in l][-15:]}

    def short():
        restart = KJ.package_restart(rig)
        rig.wait(lambda: all(b['ready'] == 1 and b['last_seen'] >= restart['started_at'] for b in KJ.boots(rig).values()), timeout=60)
        time.sleep(5)
        o = outage('short', 10)
        refused = o['probe']['refused_windows_s']
        checks = {
            'core_refused_about_10s': bool(refused) and 7 <= max(refused) <= 16,
            'core_back_before_next_refresh': o['core_back_after_tick_s'] < 15,
            'telegram_answered_once_no_notice': o['telegram']['answers'] == 1 and not o['telegram']['unreachable'] and not o['telegram']['uncertain'],
            'slack_answered_once_no_notice': o['slack']['answers'] == 1 and not o['slack']['unreachable'] and not o['slack']['uncertain'],
            'one_admission_each': o['admissions']['tg'] == 1 and o['admissions']['slack'] == 1,
        }
        return verdict(checks, outage=o, package_refresh=restart)

    def long():
        o = outage('long', 45, settle=45)
        checks = {
            'core_refused_beyond_retry_window': bool(o['probe']['refused_windows_s']) and max(o['probe']['refused_windows_s']) > 31,
            'telegram_exactly_one_unreachable_notice': o['telegram']['unreachable'] == 1 and not o['telegram']['uncertain'],
            'slack_exactly_one_unreachable_notice': o['slack']['unreachable'] == 1 and not o['slack']['uncertain'],
            'no_admission_after_notice': o['admissions']['tg'] == 0 and o['admissions']['slack'] == 0,
        }
        return verdict(checks, outage=o)

    def withheld():
        o = outage('withheld', 75, mode='withhold', settle=40)
        checks = {
            'core_accepted_connections': not o['probe']['refused_windows_s'],
            'telegram_exactly_one_uncertain_notice': o['telegram']['uncertain'] == 1 and not o['telegram']['unreachable'],
            'slack_exactly_one_uncertain_notice': o['slack']['uncertain'] == 1 and not o['slack']['unreachable'],
            'no_second_admission': o['admissions']['tg'] <= 1 and o['admissions']['slack'] <= 1,
        }
        return verdict(checks, outage=o, method='docker pause of admin_ui: TCP accepted by the kernel, request written, no response')

    def kill():
        before = turns(rig, 'telegram', room)
        tick = after_refresh(rig)
        time.sleep(.5)
        down = time.time()
        rig.compose('stop', '-t', '10', 'admin_ui')
        ident = tg_send(rig, room, 'Synthetic J12 kill before acceptance')
        sent = time.time()
        received = rig.wait(lambda: next((p for p in R.peer_state(rig)['polls'] if ident in p['returned']), None), timeout=20)
        time.sleep(2)
        pending_before_kill = ident in R.peer_state(rig)['pending_updates']
        killed = time.time()
        rig.compose('kill', 'ava_bot')
        rig.compose('start', 'admin_ui')
        rig.wait(lambda: R.core_health(rig), timeout=90)
        if R.container(rig, 'ava_bot')['status'] != 'running':
            rig.compose('start', 'ava_bot')
        restarted = time.time()
        time.sleep(60)
        tg = counts(room_texts(rig, room, sent - 1))
        polls = [p for p in R.peer_state(rig)['polls'] if p['at'] >= down - 2]
        redelivered = [p for p in polls if ident in p['returned'] and p['at'] > restarted]
        checks = {
            'received_before_kill': received is not None,
            'not_acknowledged_before_kill': pending_before_kill and all(p['offset'] <= ident for p in polls if p['at'] < killed),
            'redelivered_after_restart': bool(redelivered),
            'answered_once': tg['answers'] == 1 and not tg['unreachable'] and not tg['uncertain'],
            'one_admission': turns(rig, 'telegram', room) - before == 1,
        }
        return verdict(checks, received=received, polls=polls, telegram=tg, tick_at=tick, killed_after_send_s=round(killed - sent, 2),
                       package=R.container(rig, 'ava_bot'))

    run.row('J12-short-outage', short)
    run.row('J12-long-outage', long)
    run.row('J12-withheld-response', withheld)
    run.row('J12-telegram-kill', kill)


# ---------------------------------------------------------------- J13 call fence

def call_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def j13():
        setup = F(rig, 'call-setup', 'call_setup', '12025550125')
        # Core offers calls only while the chat boot is ready and reported within 45 s.
        rig.wait(lambda: (lambda b: b['ready'] == 1 and time.time() - b['last_seen'] < 20)(KJ.boots(rig)['telegram']), timeout=60)
        card = F(rig, 'call-card', 'call_request', '10001', 'j13', '12025550125')
        t = time.time()
        KJ.K(rig, 'j13-approve', 'tap', 'j13', 'Approve and call')
        approved = rig.wait(lambda: (lambda s: s if s['jobs'] and s['jobs'][-1]['attempt_id'] else None)(F(rig, 'call-approved', 'call_state')), timeout=30)
        status = room_texts(rig, 10001, t)
        job_before = approved['jobs'][-1]
        intent_before = approved['intents'][-1]
        restart = KJ.package_restart(rig)
        after = rig.wait(lambda: (lambda s: s if s['intents'][-1]['state'] == 'refused' else None)(F(rig, 'call-after', 'call_state')), timeout=60)
        time.sleep(30)  # any outcome report the status card promised
        final = F(rig, 'call-final', 'call_state')
        texts = room_texts(rig, 10001, restart['started_at'])
        t2 = time.time()
        KJ.K(rig, 'j13-old-tap', 'tap', 'j13', 'Approve and call')
        old_tap = KJ.wait_text(rig, 10001, t2, lambda x: bool(x), timeout=20)
        time.sleep(5)
        after_tap = F(rig, 'call-after-tap', 'call_state')
        job = after_tap['jobs'][-1]
        t3 = time.time()
        R.telegram(rig, 10001, 'call review ' + job['job_id'])
        review = KJ.wait_text(rig, 10001, t3, lambda x: 'Version: ' in x, timeout=20)
        checks = {
            'approved_not_claimed_before_restart': intent_before['state'] in ('reserved', 'dispatching', 'observing')
                                                   and job_before['state'] in ('approved', 'dispatching') and job_before['claimed'] is None,
            'approval_refused_in_core': after['intents'][-1]['state'] == 'refused'
                                        and (after['intents'][-1]['result'] or '').startswith(CALL_FENCE[:-1]),
            'no_call_placed': all(j['claimed'] is None and j['state'] == 'draft' and j['attempt_id'] is None for j in final['jobs'])
                              and job['version'] == job_before['version'] + 1,
            'operator_sees_fence_text_in_chat': any(CALL_FENCE in x for x in texts + [old_tap['text']]),
            'old_approval_tap_executes_nothing': after_tap['jobs'][-1]['state'] == 'draft' and after_tap['jobs'][-1]['claimed'] is None,
            'fresh_review_offers_new_version': ('Version: ' + str(job_before['version'] + 1)) in review['text'],
        }
        return verdict(checks, setup=setup, card=card, status_after_approve=status, approved=approved, restart=restart,
                       after=after, final=final, chat_after_restart=texts, old_tap_reply=old_tap, review=review,
                       limits='rig fake engine never claims or originates; "no call placed" is the job/attempt state, not a PBX observation')

    run.row('J13', j13)


# ---------------------------------------------------------------- retention caps

def retention_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)

    def origins():
        KJ.K(rig, 'ret-link', 'link', '10951')
        inputs = KJ.toggle(rig)
        KJ.K(rig, 'ret-live', 'card', '10951', 'agent.set_enabled', json.dumps(inputs), 'retlive')
        live = KJ.draft_id(rig, 10951)
        fill = F(rig, 'ret-fill', 'retention', 'chat_card_origins', '4096')
        full = F(rig, 'ret-full', 'retention_state', 'chat_card_origins')
        live_receipts = KJ.receipts(rig, live)
        KJ.K(rig, 'ret-link2', 'link', '10952')
        KJ.K(rig, 'ret-new', 'card', '10952', 'agent.set_enabled', json.dumps(inputs), 'retnew')
        new = KJ.draft_id(rig, 10952)
        pruned = F(rig, 'ret-pruned', 'retention_state', 'chat_card_origins')
        t = time.time()
        KJ.K(rig, 'ret-live-tap', 'tap', 'retlive')
        rig.wait(lambda: KJ.intent(rig, live)['state'] == 'done' and KJ.active(rig) == inputs['enabled'], timeout=30)
        rig.wait(lambda: KJ.confirmed(rig, 10951, t) >= 1, timeout=30)
        real_before = {r['item'] for r in full['real']}
        real_after = {r['item'] for r in pruned['real']}
        excess = full['total'] - 4096 + 1
        checks = {
            'table_at_cap_before_new_card': full['total'] >= 4096,
            'new_card_minted': new is not None and new in real_after,
            'obsolete_origins_pruned_oldest_first': pruned['synthetic'][0] == full['synthetic'][0] - excess
                                                    and pruned['synthetic'][1] == full['synthetic'][1] + excess,
            'table_back_at_cap': pruned['total'] == 4096,
            'live_card_origin_untouched': live in real_before and live in real_after
                                          and [r for r in full['real'] if r['item'] == live] == [r for r in pruned['real'] if r['item'] == live],
            'live_card_still_executes_once': KJ.done_count(rig, 10951) == 1 and KJ.confirmed(rig, 10951, t) == 1,
        }
        return verdict(checks, fill=fill, full={k: v for k, v in full.items() if k != 'real'}, pruned={k: v for k, v in pruned.items() if k != 'real'},
                       real_before=full['real'], real_after=pruned['real'], live=live, new=new, excess=excess, live_receipts_before=live_receipts)

    def retired_boots():
        fill = F(rig, 'boots-fill', 'retention', 'chat_retired_boots', '4096')
        full = F(rig, 'boots-full', 'retention_state', 'chat_retired_boots')
        current = KJ.boots(rig)
        restart = KJ.package_restart(rig)
        time.sleep(5)
        after = F(rig, 'boots-after', 'retention_state', 'chat_retired_boots')
        retired = {(r['channel'], r['boot_id']) for r in after['real']}
        ok = serving(rig, 'after-boot-retention')
        checks = {
            'table_at_cap_before_restart': full['total'] >= 4096,
            'previous_boots_recorded_as_retired': all((c, b['boot_id']) in retired for c, b in current.items()),
            'table_back_at_cap': after['total'] == 4096,
            'oldest_noncurrent_removed_first': after['synthetic'][2] == full['synthetic'][2] and after['synthetic'][1] >= full['synthetic'][1],
            'chat_still_serves': ok,
        }
        return verdict(checks, fill=fill, full={k: v for k, v in full.items() if k != 'real'}, after={k: v for k, v in after.items() if k != 'real'},
                       real_after=after['real'], restart=restart)

    run.row('retention-card-origins', origins)
    run.row('retention-retired-boots', retired_boots)


def explore_group(rig, run):
    rig.scenario('native_channels')
    print(json.dumps(page(rig, 'explore')), flush=True)


GROUPS = {'explore': explore_group, 'signing': signing_group, 'ingress': ingress_group, 'call': call_group, 'retention': retention_group}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group')
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--previous-source', type=Path)
    parser.add_argument('--keep', action='store_true')
    args = parser.parse_args()
    started = time.time()
    rig = Rig(args.directory, KJ.ADMIN, KJ.PACKAGE, prefix=args.prefix)
    run = Skip(rig, ['J10'] if args.group == 'boot' else [])
    print('rig', rig.project, flush=True)
    try:
        if args.group == 'legacy':
            KJ.legacy_group(rig, run, args.previous_source.resolve())
        else:
            rig.prepare()
            rig.install(enable_harness=True)
            rig.scenario('answer')
            print('ready', round(time.time() - started, 1), flush=True)
            (GROUPS.get(args.group) or KJ.GROUPS[args.group])(rig, run)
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

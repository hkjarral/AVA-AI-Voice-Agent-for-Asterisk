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

KJ.ADMIN = 'ava-k2fu2-admin:264aab28'
KJ.PACKAGE = 'ava-k2fu2-package:264aab28'
ANSWER = R.ANSWER
UNREACHABLE = "I couldn't reach AVA just now. Please send that again."
UNCERTAIN = "I'm not sure your last message reached AVA. If you don't get an answer shortly, please send it again."
CALL_FENCE = 'The bot restarted. Review the call draft again before approving.'
PAUSED = 'Chat is paused. Complete the clock or signing-metadata recovery shown under AVA Bot Connection before retrying.'
RESTART_UNHANDLED = "I was restarting when you sent this and didn't act on it. Please send it again if you still need it."
EXPIRED = KJ.EXPIRED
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

def paused_retry(rig, label):
    """The page's Retry while chat is paused: refused with the exact text, nothing recreated."""
    before = R.container(rig, 'ava_bot')
    ops = lambda: rig.query('SELECT id,epoch,state,kind FROM optional_migrations ORDER BY epoch')
    ops_before = ops()
    value = F(rig, 'retry-' + label, 'page_retry')
    after = R.container(rig, 'ava_bot')
    value['package_unchanged'] = (before['id'], before['started_at']) == (after['id'], after['started_at'])
    value['no_installer_run'] = ops() == ops_before
    return value


def retry_checks(r):
    return {'retry_refused_409_exact_text': r['http'] == 409 and r['detail'] == PAUSED,
            'retry_recreates_nothing': r['package_unchanged'] and r['no_installer_run']}


def signing_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    install = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
    retries = {}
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
        retry = retries['clock'] = paused_retry(rig, 'large-step')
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
            **retry_checks(retry),
        }
        return verdict(checks, retry=retry, injected_ns=injected, expected_resume_at=expected_resume, page=view, page_samples=seen,
                       status_file=st, probe=probe, probe_texts_after_recovery=late, recovered_page=recovered_view,
                       recovered_samples=recovered_seen[-3:],
                       package_log_lines=[l for l in logs.splitlines() if 'clock' in l.lower() or 'signing' in l.lower()][-10:],
                       method='persisted floor advanced 120 s past wall time (equivalent to a 120 s backward step; host clock unchanged)')

    def missing():
        before = identity()
        files_before = floor_files(rig, install)
        rig.exec('ava_bot', "import os;os.unlink('/var/lib/ava-bot/health-time." + install + "')")
        view, seen = wait_page(rig, 'missing', lambda v: bool((v['connection'] or {}).get('signing')), timeout=60)
        retry = retries['missing'] = paused_retry(rig, 'missing')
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
            **retry_checks(retry),
        }
        return verdict(checks, retry=retry, files_before=files_before, files_after=files_after, page=view, page_samples=seen, status_file=st,
                       probe=probe, repair=repair, repair_after_s=round(time.time() - repair_started, 1),
                       recovered_page=recovered_view, identity_before={k: v for k, v in before.items() if k != 'keys'},
                       keys_equal=before['keys'] == after['keys'])

    def damaged():
        files_before = floor_files(rig, install)
        backup = rig.exec('ava_bot', "print(open('/var/lib/ava-bot/health-time-initialized." + install + "','rb').read().hex())")
        before = identity()
        rig.exec('ava_bot', "p='/var/lib/ava-bot/health-time-initialized." + install + "';f=open(p,'r+b');f.write(bytes(32));f.close()")
        view, seen = wait_page(rig, 'damaged', lambda v: bool((v['connection'] or {}).get('signing')), timeout=60)
        retry = retries['damaged'] = paused_retry(rig, 'damaged')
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
            **retry_checks(retry),
        }
        return verdict(checks, retry=retry, files_before=files_before, page=view, page_samples=seen, probe=probe, repair=repair,
                       recovered_page=recovered_view)

    def final_normal():
        restart = KJ.package_restart(rig)
        time.sleep(8)
        ok = serving(rig, 'final-normal')
        view, seen = wait_page(rig, 'final-normal', online, timeout=60)
        return verdict({'restart_after_recovery_serves': ok, 'page_online_without_reason': view is not None},
                       restart=restart, page_samples=seen)

    def retry_page():
        # What an operator sees: does the page offer Retry while paused, and which text follows a click.
        seen = {k: {f: v.get(f) for f in ('http', 'detail', 'page_offers_retry', 'page_text_after_retry', 'page_pause_visible', 'channel_state', 'agent')}
                for k, v in retries.items()}
        checks = {
            'all_three_pauses_recorded': set(seen) == {'clock', 'missing', 'damaged'},
            'api_returns_exact_paused_text': all(v['http'] == 409 and v['detail'] == PAUSED for v in seen.values()),
            'page_renders_paused_text_after_retry': all(v['page_text_after_retry'] == PAUSED for v in seen.values()),
            'page_exposes_pause_even_without_retry': all(v['page_pause_visible'] for v in seen.values()),
        }
        return verdict(checks, retries=seen, method='page predicate canRetry and retryPackage() catch branch applied to the live API responses '
                       '(AvaBotPage.tsx); built bundle string count in bundle-strings.txt')

    for name, fn in (('J10-normal', normal), ('J10-small-step', small_step), ('J10-large-step', large_step),
                     ('J10-missing-floor', missing), ('J10-damaged-metadata', damaged), ('J10-normal-after', final_normal),
                     ('J10-retry-page', retry_page)):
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

    def long(seconds):
        o = outage('long-' + str(seconds), seconds, settle=45)
        refused = o['probe']['refused_windows_s']
        # Exactly one outcome per in-flight message: one unreachable notice and no admission, or
        # (Core back inside the retry window) one answer and one admission. Never both, never neither.
        one = lambda c, adm: ((c['unreachable'] == 1 and c['answers'] == 0 and adm == 0)
                              or (c['answers'] == 1 and c['unreachable'] == 0 and adm == 1)) and c['uncertain'] == 0
        checks = {
            'core_refused_about_requested': bool(refused) and seconds - 8 <= max(refused) <= seconds + 8,
            'telegram_exactly_one_outcome': one(o['telegram'], o['admissions']['tg']),
            'slack_exactly_one_outcome': one(o['slack'], o['admissions']['slack']),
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
    run.row('J12-long-44', lambda: long(44))
    run.row('J12-long-60', lambda: long(60))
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
        try:
            delivered = KJ.wait_text(rig, 10001, restart['started_at'], lambda x: CALL_FENCE in x, timeout=90)
        except AssertionError:
            delivered = None
        time.sleep(30)  # any duplicate delivery of the stored refusal
        final = F(rig, 'call-final', 'call_state')
        texts = room_texts(rig, 10001, restart['started_at'])
        fence = [x for x in texts if CALL_FENCE in x]
        job = final['jobs'][-1]
        t2 = time.time()
        KJ.K(rig, 'j13-old-tap', 'tap', 'j13', 'Approve and call')
        old_tap = KJ.wait_text(rig, 10001, t2, lambda x: bool(x), timeout=20)
        time.sleep(5)
        after_tap = F(rig, 'call-after-tap', 'call_state')
        t3 = time.time()
        R.telegram(rig, 10001, 'call review ' + job['job_id'])
        review = KJ.wait_text(rig, 10001, t3, lambda x: 'Version: ' in x, timeout=20)
        # A later restart must not deliver the stored refusal again.
        second = KJ.package_restart(rig)
        time.sleep(45)
        again = [x for x in room_texts(rig, 10001, second['started_at']) if CALL_FENCE in x]
        later = F(rig, 'call-later', 'call_state')
        checks = {
            'approved_not_claimed_before_restart': intent_before['state'] in ('reserved', 'dispatching', 'observing')
                                                   and job_before['state'] in ('approved', 'dispatching') and job_before['claimed'] is None,
            'approval_refused_in_core': after['intents'][-1]['state'] == 'refused' and after['intents'][-1]['result'] == CALL_FENCE,
            'refusal_delivered_to_chat_exactly_once': len(fence) == 1,
            'refusal_is_read_only_without_ids_or_commands': len(fence) == 1 and job['job_id'] not in fence[0] and 'call review' not in fence[0],
            'no_call_placed': all(j['claimed'] is None and j['state'] == 'draft' and j['attempt_id'] is None for j in final['jobs'] + later['jobs'])
                              and job['version'] == job_before['version'] + 1,
            'old_approval_tap_executes_nothing': after_tap['jobs'][-1]['state'] == 'draft' and after_tap['jobs'][-1]['claimed'] is None,
            'fresh_review_offers_new_version': ('Version: ' + str(job_before['version'] + 1)) in review['text'],
            'later_restart_does_not_redeliver': again == [],
            'never_approved_review_stays_draft_without_notice': later['intents'][-1]['state'] == 'draft' and later['intents'][-1]['notice'] is None,
        }
        return verdict(checks, setup=setup, card=card, status_after_approve=status, approved=approved, restart=restart,
                       after=after, delivered=delivered, final=final, chat_after_restart=texts, old_tap_reply=old_tap, review=review,
                       second_restart=second, chat_after_second_restart=room_texts(rig, 10001, second['started_at']), later=later,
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


# ---------------------------------------------------------------- shipped host-network Admin layout

HOST_SUMMARY = r"""
import json, os, socket, subprocess, sys
from api.chat import storage
from services import bot_clock_status, bot_control
names = {}
import docker
from contextlib import closing
with closing(docker.from_env(timeout=2)) as client:
    for name in (os.getenv('AAVA_ADMIN_UI_CONTAINER_NAME'), 'admin_ui', os.getenv('HOSTNAME')):
        if not name:
            continue
        try:
            c = client.containers.get(name)
            names[name] = {k: c.labels.get(k) for k in ('com.docker.compose.project', 'com.docker.compose.service')}
        except docker.errors.NotFound:
            names[name] = 'not_found'
with storage():
    value = bot_control.summary(verifier_started_ns=0)
print(json.dumps({'hostname': socket.gethostname(), 'HOSTNAME': os.getenv('HOSTNAME'),
                  'configured_name': os.getenv('AAVA_ADMIN_UI_CONTAINER_NAME'), 'lookups': names,
                  'connection': value.get('connection')}))
"""


def hostnet_group(rig, run):
    """Admin as shipped: network_mode host, container_name admin_ui, no configured name, real socket.

    A second, read-only Admin process from the candidate image shares this rig's Core state and
    reads the live package; it never listens on a port and is removed at the end.
    """
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    install = R.one(rig, 'SELECT install_id FROM bot_install')['install_id']
    if rig.docker('ps', '-a', '-q', '--filter', 'name=^/admin_ui$'):
        raise RuntimeError('a container named admin_ui already exists; host layout check not run')
    admin = rig.config['services']['admin_ui']
    args = ['run', '-d', '--name', 'admin_ui', '--network', 'host', '--user', '1000:1000', '--group-add', '0', '--cap-drop', 'ALL',
            '--label', 'com.docker.compose.project=' + rig.project, '--label', 'com.docker.compose.service=admin_ui',
            '--label', 'com.ava.qualification.project=' + rig.project,
            '--mount', 'type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock']
    for m in admin['volumes']:
        src = m['source'] if m['type'] == 'bind' else rig.config['volumes'][m['source']]['name']
        args += ['--mount', 'type=' + m['type'] + ',src=' + src + ',dst=' + m['target'] + (',readonly' if m.get('read_only') else '')]
    for k, v in admin['environment'].items():
        if k not in ('AAVA_ADMIN_UI_CONTAINER_NAME', 'HOSTNAME', 'DOCKER_HOST'):
            args += ['-e', k + '=' + v]
    rig.docker(*args, '--entrypoint', 'python', admin['image'], '-c', 'import signal;signal.pause()')

    def hsum(label):
        value = json.loads(rig.docker('exec', 'admin_ui', 'python', '-c', HOST_SUMMARY).splitlines()[-1])
        value['at'] = time.time()
        rig.record('hostnet-' + label, value)
        return value

    def until(label, predicate, timeout=75):
        seen = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            v = hsum(label + '-' + str(len(seen)))
            seen.append(v)
            if predicate(v):
                return v, seen
            time.sleep(3)
        return None, seen

    online = lambda v: (v['connection'] or {}).get('status') == 'online' and not v['connection'].get('clock') and not v['connection'].get('signing')
    try:
        def healthy():
            v, seen = until('online', online)
            first = seen[0]
            checks = {
                'hostname_is_not_container_name': first['HOSTNAME'] not in ('admin_ui', rig.project + '-admin-ui') and first['hostname'] == first['HOSTNAME'],
                'no_configured_name': first['configured_name'] is None,
                'admin_ui_name_resolves_to_this_project': first['lookups'].get('admin_ui') == {
                    'com.docker.compose.project': rig.project, 'com.docker.compose.service': 'admin_ui'},
                'hostname_lookup_not_found': first['lookups'].get(first['HOSTNAME']) == 'not_found',
                'summary_online_for_healthy_bot': v is not None,
                'rig_page_agrees': online(page(rig, 'hostnet-rig')),
            }
            return verdict(checks, first=first, samples=[{'at': x['at'], 'connection': x['connection']} for x in seen])

        def clock():
            now = floor_files(rig, install)['now_ns']
            injected = now + 120 * 10**9
            write_floor(rig, install, injected)
            expected_resume = (injected - 30 * 10**9 + 1 + 999_999_999) // 10**9
            v, seen = until('clock', lambda v: bool((v['connection'] or {}).get('clock')), timeout=60)
            c = (v or {}).get('connection') or {}
            time.sleep(max(0, expected_resume + 2 - time.time()))
            back, back_seen = until('clock-recovered', online, timeout=90)
            checks = {
                'clock_reason_shown': (c.get('clock') or {}).get('reason') == 'clock_moved_back' and c.get('status') == 'not_ready',
                'resume_time_matches': bool(c.get('clock')) and abs(__import__('datetime').datetime.fromisoformat(c['clock']['resume_at']).timestamp() - expected_resume) <= 1,
                'online_again_after_resume': back is not None,
            }
            return verdict(checks, shown=v, recovered=back, samples=[{'at': x['at'], 'connection': x['connection']} for x in seen + back_seen],
                           method='persisted floor advanced 120 s past wall time (host clock unchanged)')

        def signing():
            rig.exec('ava_bot', "import os;os.unlink('/var/lib/ava-bot/health-time." + install + "')")
            v, seen = until('missing', lambda v: bool((v['connection'] or {}).get('signing')), timeout=60)
            try:
                repair = {'ok': True, 'output': rig.compose(*REPAIR)}
            except RuntimeError:
                repair = {'ok': False}
            back, _ = until('missing-repaired', online, timeout=90)
            backup = rig.exec('ava_bot', "print(open('/var/lib/ava-bot/health-time-initialized." + install + "','rb').read().hex())")
            rig.exec('ava_bot', "p='/var/lib/ava-bot/health-time-initialized." + install + "';f=open(p,'r+b');f.write(bytes(32));f.close()")
            d, dseen = until('damaged', lambda v: bool((v['connection'] or {}).get('signing')), timeout=60)
            rig.exec('ava_bot', "import os;p='/var/lib/ava-bot/health-time-initialized." + install + "';t=p+'.k2fu';"
                     "open(t,'wb').write(bytes.fromhex('" + backup.strip() + "'));os.chmod(t,0o600);os.replace(t,p)")
            back2, _ = until('damaged-restored', online, timeout=90)
            checks = {
                'missing_reason_shown': ((v or {}).get('connection') or {}).get('signing') == {'reason': 'health_time_missing', 'repair': 'validated_marker'},
                'missing_repaired_online': repair['ok'] and back is not None,
                'damaged_reason_shown': ((d or {}).get('connection') or {}).get('signing') == {'reason': 'health_time_corrupt', 'repair': 'private_backup'},
                'damaged_restored_online': back2 is not None,
            }
            return verdict(checks, missing=v, repaired=back, damaged=d, restored=back2, repair=repair)

        run.row('HOSTNET-online', healthy)
        run.row('HOSTNET-clock', clock)
        run.row('HOSTNET-signing', signing)
    finally:
        try:
            (rig.directory / 'hostnet-admin.log').write_text(rig.docker('logs', 'admin_ui'))
            labels = json.loads(rig.docker('inspect', 'admin_ui'))[0]['Config']['Labels']
            if labels.get('com.ava.qualification.project') == rig.project:
                rig.docker('rm', '-f', 'admin_ui')
        except RuntimeError:
            pass


# ---------------------------------------------------------------- two-chat Telegram concurrency

def concurrency_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    a, b = 10971, 10972
    for room in (a, b):
        KJ.K(rig, 'link-' + str(room), 'link', str(room))

    def two_chat():
        delay = 20
        R.control(rig, mode='answer', completion_delay=delay)
        R.peer_post(rig, {'reset_peak': True})
        before = {room: turns(rig, 'telegram', room) for room in (a, b)}
        t = time.time()
        ida = tg_send(rig, a, 'Synthetic slow turn chat A')
        time.sleep(.5)
        idb = tg_send(rig, b, 'Synthetic slow turn chat B')
        replies = rig.wait(lambda: (lambda x, y: (x, y) if x and y else None)(
            [m for m in R.texts(rig, a, t) if m['body'].get('text') == ANSWER],
            [m for m in R.texts(rig, b, t) if m['body'].get('text') == ANSWER]), timeout=120)
        time.sleep(10)
        R.control(rig, completion_delay=0)
        state = R.peer_state(rig)
        ra = [m for m in R.texts(rig, a, t) if m['body'].get('text') == ANSWER]
        rb = [m for m in R.texts(rig, b, t) if m['body'].get('text') == ANSWER]
        polls = [p for p in state['polls'] if p.get('received', p['at']) >= t - 1]
        done = {ida: ra[0]['at'], idb: rb[0]['at']}
        early = [p for p in polls for u, at in done.items() if p['offset'] > u and p.get('received', p['at']) < at]
        b_while_a = [p for p in polls if idb in p['returned'] and p.get('received', p['at']) < done[ida]]
        checks = {
            'each_chat_answered_once': len(ra) == 1 and len(rb) == 1,
            'answered_concurrently_not_serially': abs(ra[0]['at'] - rb[0]['at']) < delay / 2 and max(ra[0]['at'], rb[0]['at']) - t < delay + 15,
            'engine_saw_both_turns_at_once': state['counters']['peak_completions'] >= 2,
            'chat_b_fetched_while_a_unfinished': bool(b_while_a),
            'offset_never_passes_unfinished_update': not early,
            'one_admission_each': all(turns(rig, 'telegram', room) - before[room] == 1 for room in (a, b)),
        }
        return verdict(checks, update_ids={'a': ida, 'b': idb}, sent_at=t, answered_at={'a': ra[0]['at'] if ra else None, 'b': rb[0]['at'] if rb else None},
                       peak_completions=state['counters']['peak_completions'], polls=polls, violations=early,
                       method='fake engine holds each completion %d s; offset checked against each update\'s answer time (peer clock)' % delay)

    run.row('TG-two-chat-concurrency', two_chat)


# ---------------------------------------------------------------- pre-boot ordinary messages and callbacks

def tg_send_at(rig, room, text, date):
    stamp = time.time_ns() // 1000
    R.peer_post(rig, {'telegram': {'update_id': stamp, 'message': {'message_id': stamp, 'date': int(date),
        'chat': {'id': room, 'type': 'private'}, 'from': {'id': room, 'is_bot': False, 'language_code': 'en'}, 'text': text}}})
    return stamp


def all_turns(rig):
    return R.one(rig, 'SELECT count(*) AS n FROM agent_turns')['n']


def preboot_group(rig, run):
    R.control(rig, mode='answer', completion_delay=0, send_delay=0, hold_queue=False)
    rooms = {'recent': 10961, 'old': 10962, 'tap': 10963, 'unlinked': 10964, 'text': 10965}
    for room in rooms.values():
        KJ.K(rig, 'link-' + str(room), 'link', str(room))
    inputs = KJ.toggle(rig)
    KJ.K(rig, 'pb-card', 'card', str(rooms['tap']), 'agent.set_enabled', json.dumps(inputs), 'pbtap')
    card_id = KJ.draft_id(rig, rooms['tap'])
    active_before = KJ.active(rig)
    turns_before = {k: turns(rig, 'telegram', r) for k, r in rooms.items()}
    # The package is down; these arrive while it restarts (dates are the native send times).
    rig.compose('stop', '-t', '20', 'ava_bot')
    stopped = time.time()
    sent = {
        'recent': tg_send_at(rig, rooms['recent'], 'Synthetic preboot five minutes', stopped - 300),
        'old': tg_send_at(rig, rooms['old'], 'Synthetic preboot eleven minutes', stopped - 660),
        'unlinked': tg_send_at(rig, rooms['unlinked'], 'Synthetic preboot then unlinked', stopped - 120),
        'text': tg_send_at(rig, rooms['text'], 'Approve', stopped - 120),
    }
    KJ.K(rig, 'pb-tap', 'tap', 'pbtap')
    unlinked = F(rig, 'pb-unlink', 'unlink', str(rooms['unlinked']))
    total_before = all_turns(rig)  # after the unlink (its own history may go with the link)
    rig.compose('start', 'ava_bot')
    up = time.time()
    rig.wait(lambda: all(b['ready'] == 1 and b['last_seen'] >= up for b in KJ.boots(rig).values()), timeout=90)
    registered = time.time()
    time.sleep(45)
    msgs = {k: room_texts(rig, r, up) for k, r in rooms.items()}
    total_mid = all_turns(rig)
    # A fresh message from the unlinked chat, for the normal refusal wording.
    t = time.time()
    R.telegram(rig, rooms['unlinked'], 'Synthetic fresh message after unlink')
    try:
        fresh_refusal = KJ.wait_text(rig, rooms['unlinked'], t, lambda x: bool(x), timeout=30)['text']
    except AssertionError:
        fresh_refusal = None
    # A later restart re-delivers nothing.
    second = KJ.package_restart(rig)
    time.sleep(40)
    repeat = {k: room_texts(rig, r, second['started_at']) for k, r in rooms.items()}
    timing = {'stopped_at': stopped, 'started_at': up, 'boots_ready_after_start_s': round(registered - up, 1),
              'age_at_start_s': {'recent': round(up - (stopped - 300)), 'old': round(up - (stopped - 660)), 'unlinked_and_text': round(up - (stopped - 120))}}
    rig.record('preboot-state', {'timing': timing, 'sent': sent, 'messages': msgs, 'repeat': repeat, 'card': card_id, 'unlink': unlinked,
                                 'fresh_refusal': fresh_refusal, 'second_restart': second})

    def recent():
        m = msgs['recent']
        return verdict({'answered_once_after_restart': m.count(ANSWER) == 1, 'no_restart_notice': RESTART_UNHANDLED not in m,
                        'one_admission': turns(rig, 'telegram', rooms['recent']) - turns_before['recent'] == 1,
                        'not_repeated_after_later_restart': not repeat['recent']},
                       messages=m, timing=timing)

    def old():
        m = msgs['old']
        return verdict({'restart_notice_exactly_once': m.count(RESTART_UNHANDLED) == 1 and len(m) == 1,
                        'no_answer_no_admission': ANSWER not in m and turns(rig, 'telegram', rooms['old']) == turns_before['old'],
                        'not_repeated_after_later_restart': not repeat['old']},
                       messages=m, timing=timing)

    def tap():
        m = msgs['tap']
        # The restart retires the old draft (its row may be gone); nothing may have executed.
        return verdict({'expired_wording_once': m.count(EXPIRED) == 1 and len(m) == 1,
                        'card_not_executed': (KJ.intent(rig, card_id) or {}).get('state') != 'done'
                                             and KJ.done_count(rig, rooms['tap']) == 0 and KJ.active(rig) == active_before,
                        'not_repeated_after_later_restart': not repeat['tap']},
                       messages=m, intent=KJ.intent(rig, card_id), receipts=KJ.receipts(rig, card_id))

    def text():
        m = msgs['text']
        return verdict({'expired_wording_once': m.count(EXPIRED) == 1 and len(m) == 1,
                        'nothing_executed': KJ.done_count(rig, rooms['text']) == 0 and KJ.done_count(rig, rooms['tap']) == 0
                                            and KJ.active(rig) == active_before,
                        'not_repeated_after_later_restart': not repeat['text']}, messages=m)

    def gone():
        m = msgs['unlinked']
        return verdict({'link_removed_before_restart': unlinked['removed'],
                        'not_answered': ANSWER not in m,
                        'refused_like_any_unlinked_message': bool(m) and fresh_refusal is not None and m == [fresh_refusal],
                        'no_agent_turn': total_mid - total_before == 1,  # the five-minute message only
                        'not_repeated_after_later_restart': not [x for x in repeat['unlinked'] if x != fresh_refusal]},
                       messages=m, fresh_refusal=fresh_refusal, turns={'before': total_before, 'after_restart': total_mid})

    run.row('PB-5min-answered', recent)
    run.row('PB-11min-notice', old)
    run.row('PB-button-expired', tap)
    run.row('PB-text-approve-expired', text)
    run.row('PB-unlinked-refused', gone)


def explore_group(rig, run):
    rig.scenario('native_channels')
    print(json.dumps(page(rig, 'explore')), flush=True)


GROUPS = {'explore': explore_group, 'signing': signing_group, 'ingress': ingress_group, 'call': call_group, 'retention': retention_group,
          'hostnet': hostnet_group, 'concurrency': concurrency_group, 'preboot': preboot_group}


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

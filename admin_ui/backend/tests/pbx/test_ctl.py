"""The fixed control protocol on synthetic AF_UNIX sockets with no PBX connection."""
from concurrent.futures import ThreadPoolExecutor
import socket
import time

import pytest

from pbx_helper import ctl


@pytest.mark.parametrize(('command','arg'), [
    ('core show version', None), (ctl.Command.VERSION, 'extra'),
    ('core show application Stasis', None), (ctl.Command.APPLICATIONS, 'Stasis'),
    (ctl.Command.DIALPLAN_SHOW,None), (ctl.Command.DIALPLAN_SHOW,'name with spaces'),
    (ctl.Command.DIALPLAN_SHOW,'x\n'), (ctl.Command.DIALPLAN_SHOW,'x'*65),
    (ctl.Command.DIALPLAN_SHOW,'not/a/context'),
    (ctl.Command.MODULES,'extra'),(ctl.Command.MODULE_EXACT,None),
    (ctl.Command.MODULE_EXACT,'../x.so'),(ctl.Command.MODULE_EXACT,'x.so;quit'),
    (ctl.Command.MODULE_EXACT,'x.so extra'),
])
def test_unknown_commands_and_arguments_never_open_socket(command, arg, monkeypatch):
    monkeypatch.setattr(socket,'socket',lambda *_: pytest.fail('opened a socket'))
    with pytest.raises(ValueError):
        ctl.run(command,arg)


def exchange(tmp_path,monkeypatch,reply,*,command=None,arg=None,timeout=1):
    # macOS has a short Unix socket pathname limit.
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(dir='/tmp',prefix='avactl-') as short:
        path = str(Path(short)/'ctl')
        monkeypatch.setattr(ctl,'SOCKET_PATH',path)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as server, ThreadPoolExecutor(1) as worker:
            server.bind(path)
            server.listen(1)
            def peer():
                with server.accept()[0] as client:
                    return reply(client)
            task = worker.submit(peer)
            try:
                output = ctl.run(command or ctl.Command.CHANNELS,arg,timeout_s=timeout)
            finally:
                observed = task.result(timeout=2)
            return output,observed


def test_framing_and_closed_set(tmp_path,monkeypatch):
    assert {c.value for c in ctl.Command} == {
        'core show help', '<installed display>', 'core show applications', 'bridge show all', 'bridge technology show',
        'core show taskprocessors','core show taskprocessor alerted subsystems','module show','module show like {module}','core show codecs','core show codecs audio','core show codecs video','core show codecs image','core show codecs text','core show channeltypes','core show file formats','core show image formats','pjsip show version','queue show','pjsip show endpoints','pjsip show contacts','module reload res_pjsip.so','pjsip qualify','core show uptime','core show uptime seconds','core show calls','core show calls uptime','core show calls uptime seconds','module show like res_pjsip.so','core show version','core show settings','core show channels count',
        'http show status','pjsip show registrations','dialplan reload','module reload res_ari.so','dialplan show','dialplan show {number}@from-internal','ari show users','ari show apps','core show channels concise','channel request hangup','queue show {queue}','queue pause member','queue unpause member'}
    def reply(client):
        client.sendall(b'fixture/123/20.20.1\n')
        payload = client.recv(512)
        client.sendall(b'recorded context output\n')
        return payload
    text, payload = exchange(tmp_path,monkeypatch,reply,command=ctl.Command.DIALPLAN_SHOW,arg='Desk-01')
    assert payload == b'cli quit after dialplan show Desk-01\x00'
    assert text == 'recorded context output\n'
    _, payload = exchange(tmp_path,monkeypatch,reply,command=ctl.Command.EXTENSION_SHOW,arg='00081')
    assert payload == b'cli quit after dialplan show 00081@from-internal\x00'
    _, payload = exchange(tmp_path,monkeypatch,reply,command=ctl.Command.MODULE_EXACT,arg='chan_Test-2.so')
    assert payload == b'cli quit after module show like chan_Test-2.so\x00'
    _, payload = exchange(tmp_path,monkeypatch,reply,command=ctl.Command.MODULES)
    assert payload == b'cli quit after module show\x00'


def test_global_deadline_on_slow_peer(tmp_path,monkeypatch):
    def slow(client):
        client.sendall(b'fixture/123/20.20.1\n')
        client.recv(512)
        for _ in range(20):
            try:
                client.sendall(b'x')
            except OSError:
                return
            time.sleep(.01)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        exchange(tmp_path,monkeypatch,slow,timeout=.045)
    assert time.monotonic() - started < .5


def test_e2_context_and_ari_acl_columns():
    listing = "[ Context 'from-internal-custom' created by 'pbx_config' ]\n  's' => 1. NoOp()\nInclude => 'fixture' [pbx_config]\n"
    assert ctl.parse_dialplan_context(listing) == ["'s' => 1. NoOp()", "Include => 'fixture' [pbx_config]"]
    assert ctl.parse_ari_users('r/o?  ACL?  Username\n----  ----  --------\n Yes No  fixture') == [ctl.AriUser('fixture',True)]
    assert ctl.parse_ari_users('r/o?  ACL?  Username\n----  ----  --------\n No Yes  fixture') == [ctl.AriUser('fixture',False)]
    assert ctl.parse_ari_users('r/o?  ACL?  Username\n----  ----  --------\n') == []


def test_channel_count_and_version_synthetic_format():
    assert ctl.parse_channel_count('0 active channels\n0 active calls\n1 call processed') == 0
    assert ctl.parse_channel_count('1 active channel\n1 active call\n') == 1
    assert ctl.parse_version('Asterisk 20.20.1 built by builder @ fixture on a x86_64') == '20.20.1'


@pytest.mark.parametrize(('name','bad'), [
    ('parse_channel_count','error\n0 active channels'),
    ('parse_channel_count','0 active channels\n3 active channels'),
    ('parse_dialplan_context','There is no existence of context'),
    ('parse_dialplan_context',"[ Context 'fixture' created by 'pbx_config' ]\nPermission denied"),
    ('parse_ari_users','Yes  No  fixture'),
    ('parse_ari_users','r/o?  ACL?  Username\nUnknown column layout'),
    ('parse_version','core show version: permission denied'),
    ('parse_ari_apps','Permission denied'),
])
def test_unrecognized_output_never_proves_absence(name,bad):
    with pytest.raises(ctl.UnrecognisedOutput):
        getattr(ctl,name)(bad)


def test_pinned_asterisk_20_source_formats():
    assert ctl.parse_ari_users('r/o?  ACL?  Username\n----  ----  --------\nYes   No    synthetic') == [ctl.AriUser('synthetic',True)]
    assert ctl.parse_ari_apps('Application Name         \n=========================\nfixture\n') == ['fixture']
    assert ctl.parse_ari_apps('Application Name         \n=========================\n') == []
    absent = "There is no existence of 'fixture' context"
    assert ctl.parse_dialplan_context(absent) is None
    assert ctl.parse_dialplan_context(absent+"\nCommand 'dialplan show fixture' failed.") is None
    with pytest.raises(ctl.UnrecognisedOutput):
        ctl.parse_dialplan_context(absent+"\nCommand 'dialplan show other' failed.")
    assert ctl.parse_channel_count('3 active channels\n2 of 10 max active calls (20.00% of capacity)\n17 calls processed') == 3


@pytest.mark.parametrize('value', ['relative/path','/','/srv/../etc','/srv/pbx\tunsafe','/srv//pbx'])
def test_core_settings_rejects_ambiguous_directory(value):
    with pytest.raises(ctl.UnrecognisedOutput):
        ctl.parse_config_directory('* Directories\n  Configuration directory:     '+value+'\n')


def test_core_settings_requires_exactly_one_reported_directory():
    text='Asterisk settings\n* Directories\n  Configuration directory:     /srv/pbx config\n  Module directory:  /example'
    assert ctl.parse_config_directory(text)=='/srv/pbx config'
    with pytest.raises(ctl.UnrecognisedOutput):
        ctl.parse_config_directory(text+'\n  Configuration directory:  /elsewhere')

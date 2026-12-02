"""Bounded local status reads disclose only the current installation's clock reason."""
import json
import subprocess

import pytest

from services import bot_clock_status as clock

INSTALL = 'a' * 32


def record(**changes):
    value = dict(reason='clock_moved_back', install_id=INSTALL, resume_at=130, observed_at=100)
    value.update(changes)
    return json.dumps({'channels': {'state':'running', 'clock': value}}).encode()


def test_current_clock_record_folds_verifier_start():
    assert clock.parse(record(), INSTALL, now=105, verifier_started_ns=140_000_000_001) == {
        'reason': 'clock_moved_back', 'resume_at': 141}


@pytest.mark.parametrize('changes', [dict(install_id='b'*32), dict(reason='raw secret'),
    dict(observed_at=0), dict(observed_at=200), dict(resume_at=True), dict(extra='secret')])
def test_untrusted_or_stale_record_is_generic(changes):
    assert clock.parse(record(**changes), INSTALL, now=105, verifier_started_ns=0) is None


def test_actual_reader_process_has_deadline_and_no_logs(monkeypatch):
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        raise subprocess.TimeoutExpired(args, kwargs['timeout'])
    monkeypatch.setattr(clock.subprocess, 'run', run)
    assert clock.read(INSTALL, now=105, verifier_started_ns=0) is clock.UNAVAILABLE
    assert calls[0][1]['timeout'] <= 2
    assert calls[0][1]['stderr'] == subprocess.DEVNULL


def test_reader_single_flight_and_monotonic_failure_cache(monkeypatch):
    monkeypatch.setattr(clock, '_cache', (None, 0, None))
    ticks = [10.0]
    monkeypatch.setattr(clock.time, 'monotonic', lambda: ticks[0])
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        assert clock.read(INSTALL, now=50, verifier_started_ns=0) is clock.UNAVAILABLE
        raise subprocess.TimeoutExpired(args, kwargs['timeout'])
    monkeypatch.setattr(clock.subprocess, 'run', run)
    assert clock.read(INSTALL, now=105, verifier_started_ns=0) is clock.UNAVAILABLE
    assert clock.read(INSTALL, now=1, verifier_started_ns=0) is clock.UNAVAILABLE
    assert len(calls)==1
    ticks[0]=13
    assert clock.read(INSTALL, now=1, verifier_started_ns=0) is clock.UNAVAILABLE
    assert len(calls)==2


def test_reader_reaps_actual_hung_process(monkeypatch):
    monkeypatch.setattr(clock, '_cache', (None, 0, None))
    monkeypatch.setattr(clock, '_READER', 'import time; time.sleep(30)')
    started = clock.time.monotonic()
    assert clock.read(INSTALL, now=105, verifier_started_ns=0) is clock.UNAVAILABLE
    assert clock.time.monotonic()-started < 3


def test_archive_worker_reads_exact_existing_supervisor_file_shape(tmp_path, monkeypatch):
    import io
    import tarfile
    payload=record()
    archive=io.BytesIO()
    with tarfile.open(fileobj=archive,mode='w') as tar:
        info=tarfile.TarInfo('ava-bot-status.json'); info.size=len(payload)
        tar.addfile(info,io.BytesIO(payload))
    (tmp_path/'status.tar').write_bytes(archive.getvalue())
    (tmp_path/'docker.py').write_text('''
from pathlib import Path
class Container:
    id='synthetic-admin'
    attrs={'Mounts':[{'Type':'bind','Source':'/synthetic/checkout','Destination':'/app/project'}]}
    labels={'com.docker.compose.project':'synthetic-project','com.docker.compose.service':'admin_ui'}
    def get_archive(self,path,chunk_size):
        assert chunk_size==4096
        assert path=='/tmp/ava-bot-status.json'
        return iter([Path(__file__).with_name('status.tar').read_bytes()]),{}
class Client:
    containers=None
    def __init__(self): self.containers=self
    def close(self): pass
    def get(self,name): return Container()
    def list(self,filters):
        assert filters=={'label':['com.docker.compose.project=synthetic-project','com.docker.compose.service=ava_bot']}
        return [Container()]
def from_env(timeout):
    assert timeout==1
    return Client()
''')
    monkeypatch.setenv('PYTHONPATH',str(tmp_path))
    monkeypatch.setenv('HOSTNAME','synthetic-admin')
    monkeypatch.setenv('HOST_PROJECT_ROOT','/synthetic/checkout')
    monkeypatch.setattr(clock,'_cache',(None,0,None))
    assert clock.read(INSTALL,now=105,verifier_started_ns=0)=={'reason':'clock_moved_back','resume_at':130}


def test_valid_report_without_clock_uses_health_but_invalid_report_is_uncertain():
    clear=b'{"channels":{"state":"running","restarts":2},"harness":{"state":"off"}}'
    assert clock._decode(clear,INSTALL,now=105,verifier_started_ns=0) is None
    for raw in (b'', b'{"channels":{}}', b'{"channels":{"state":"running","clock":{}}}',
                b'{"channels":{"state":"backoff"}}', record(install_id='b'*32)):
        assert clock._decode(raw,INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE


@pytest.mark.parametrize('lookup',['configured','default','hostname','wrong_service','wrong_project','wrong_mount','ambiguous','foreign_first'])
def test_installed_sdk_reader_uses_only_bounded_docker_gets(monkeypatch,lookup):
    """The real installed SDK talks to a synthetic HTTP API, never a daemon."""
    import base64
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import io
    import tarfile
    import threading
    from urllib.parse import parse_qs, urlsplit

    payload=record()
    archive=io.BytesIO()
    with tarfile.open(fileobj=archive,mode='w') as tar:
        info=tarfile.TarInfo('ava-bot-status.json'); info.size=len(payload)
        tar.addfile(info,io.BytesIO(payload))
    requests=[]
    admin_name={'configured':'custom-admin','default':'admin_ui','ambiguous':'custom-admin','foreign_first':'custom-admin'}.get(lookup,'synthetic-admin')
    project='' if lookup=='wrong_project' else 'synthetic-project'
    class DockerAPI(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            url=urlsplit(self.path); requests.append((self.command,url.path,parse_qs(url.query)))
            headers={}
            if url.path=='/version':
                data={'ApiVersion':'1.45','MinAPIVersion':'1.24'}
            elif url.path in (f'/v1.45/containers/{admin_name}/json','/v1.45/containers/synthetic-bot/json') or (lookup in ('ambiguous','foreign_first') and url.path=='/v1.45/containers/admin_ui/json'):
                bot='synthetic-bot' in url.path
                service='ava_bot' if bot else 'engine' if lookup=='wrong_service' else 'admin_ui'
                name=url.path.split('/')[-2]
                foreign=lookup=='foreign_first' and name=='custom-admin'
                source='/other/checkout' if lookup=='wrong_mount' or foreign else '/synthetic/checkout'
                data={'Id':'synthetic-bot' if bot else name,
                      'Mounts':[{'Type':'bind','Source':source,'Destination':'/app/project'}],
                      'Config':{'Labels':{'com.docker.compose.project':'foreign-project' if foreign else project,'com.docker.compose.service':service}},'State':{'Running':True}}
            elif url.path=='/v1.45/containers/json':
                data=[{'Id':'synthetic-bot'}]
            elif url.path=='/v1.45/containers/synthetic-bot/archive':
                data=archive.getvalue()
                headers={'X-Docker-Container-Path-Stat':base64.b64encode(json.dumps({'name':'ava-bot-status.json','size':len(payload),'mode':0o100600,'mtime':'2026-12-02T00:00:00Z','linkTarget':''}).encode()).decode()}
            else:
                self.send_error(404); return
            body=data if isinstance(data,bytes) else json.dumps(data).encode()
            self.send_response(200)
            for key,value in headers.items(): self.send_header(key,value)
            self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_POST(self):
            requests.append((self.command,self.path,{})); self.send_error(405)
    server=ThreadingHTTPServer(('127.0.0.1',0),DockerAPI)
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        monkeypatch.setenv('DOCKER_HOST',f'tcp://127.0.0.1:{server.server_port}')
        monkeypatch.delenv('DOCKER_TLS_VERIFY',raising=False)
        monkeypatch.delenv('DOCKER_CERT_PATH',raising=False)
        monkeypatch.setenv('HOSTNAME','host-machine' if lookup in ('configured','default') else admin_name)
        monkeypatch.delenv('COMPOSE_PROJECT_NAME',raising=False)
        monkeypatch.setenv('HOST_PROJECT_ROOT','/synthetic/checkout')
        monkeypatch.setenv('PROJECT_ROOT','/app/project')
        if lookup in ('configured','ambiguous','foreign_first'):monkeypatch.setenv('AAVA_ADMIN_UI_CONTAINER_NAME',admin_name)
        else:monkeypatch.delenv('AAVA_ADMIN_UI_CONTAINER_NAME',raising=False)
        monkeypatch.setattr(clock,'_cache',(None,0,None))
        value=clock.read(INSTALL,now=105,verifier_started_ns=0)
        if lookup in ('wrong_service','wrong_project','wrong_mount','ambiguous'):
            assert value is clock.UNAVAILABLE
            assert not any(path.endswith('/archive') or path=='/v1.45/containers/json' for _,path,_ in requests)
            return
        assert value=={'reason':'clock_moved_back','resume_at':130}
        assert requests and all(method=='GET' for method,_,_ in requests)
        listing=next(query for _,path,query in requests if path=='/v1.45/containers/json')
        assert set(json.loads(listing['filters'][0])['label'])=={'com.docker.compose.project=synthetic-project','com.docker.compose.service=ava_bot'}
        assert requests[-1][1:] == ('/v1.45/containers/synthetic-bot/archive',{'path':['/tmp/ava-bot-status.json']})
    finally:
        server.shutdown(); server.server_close(); thread.join(2)
        assert not thread.is_alive()


def signing_record(reason='health_time_missing',repair='validated_marker',**changes):
    value=dict(reason=reason,repair=repair,install_id=INSTALL,observed_at=100)
    value.update(changes)
    return json.dumps({'channels':{'state':'backoff','signing':value}}).encode()


@pytest.mark.parametrize('reason,repair',[('health_time_missing','validated_marker'),
    ('health_time_missing','private_backup'),('health_time_corrupt','private_backup')])
def test_current_signing_reason_exposes_only_fixed_repair_enum(reason,repair):
    assert clock._decode(signing_record(reason,repair),INSTALL,now=105,verifier_started_ns=0)=={'reason':reason,'repair':repair}


@pytest.mark.parametrize('changes',[dict(install_id='b'*32),dict(observed_at=0),dict(observed_at=200),
    dict(reason='raw private text'),dict(repair='run arbitrary command'),dict(extra='secret')])
def test_signing_reason_rejects_stale_or_untyped_metadata(changes):
    assert clock._decode(signing_record(**changes),INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE


def test_corrupt_metadata_never_promises_validated_marker_repair():
    assert clock._decode(signing_record('health_time_corrupt','validated_marker'),INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE


def test_contended_reader_reuses_only_matching_install_revalidated_cache(monkeypatch):
    monkeypatch.setattr(clock,'_cache',(INSTALL,0,b'{"channels":{"state":"running"}}'))
    with clock._lock:
        assert clock.read(INSTALL,now=105,verifier_started_ns=0) is None
        assert clock.read('b'*32,now=105,verifier_started_ns=0) is clock.UNAVAILABLE
    monkeypatch.setattr(clock,'_cache',(INSTALL,0,record()))
    with clock._lock:
        assert clock.read(INSTALL,now=105,verifier_started_ns=150_000_000_001)=={'reason':'clock_moved_back','resume_at':151}
        assert clock.read(INSTALL,now=200,verifier_started_ns=0) is clock.UNAVAILABLE

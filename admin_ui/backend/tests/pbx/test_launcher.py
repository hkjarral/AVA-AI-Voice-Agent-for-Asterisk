import asyncio
import json
import socket
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import docker
import pytest

from services import pbx_launcher as launcher


DIGEST = "sha256:" + "a" * 64
SAMPLE = "synthetic-stdin-only"


class Daemon:
    def __init__(self):
        self.containers = self
        self.self_attrs = {"Image": DIGEST, "State": {"Running": True}}
        self.spec = None
        self.helper = SimpleNamespace(attach_socket=self.attach, start=self.start,
                                      kill=self.kill, remove=self.remove)
        self.reply = (1, b'{"ok":true}')
        self.delay = 0
        self.killed = False
        self.removed = False
        self.payload = b""

    def get(self, name):
        assert name == "fixture-admin"
        return SimpleNamespace(attrs=self.self_attrs)

    def create(self, **spec):
        self.spec = spec
        return self.helper

    def attach(self, *, params):
        assert params == dict(stdin=1, stdout=1, stderr=1, stream=1)
        self.client, self.server = socket.socketpair()
        return self.client

    def start(self):
        def run():
            with self.server:
                while chunk := self.server.recv(4096):
                    self.payload += chunk
                time.sleep(self.delay)
                channel, data = self.reply
                try:
                    self.server.sendall(struct.pack(">BxxxI", channel, len(data)) + data)
                except OSError:
                    pass
        threading.Thread(target=run, daemon=True).start()

    def kill(self):
        self.killed = True

    def remove(self, **_):
        self.removed = True

    def close(self):
        pass


@pytest.fixture
def daemon(monkeypatch):
    obj = Daemon()
    monkeypatch.setenv("AAVA_ADMIN_UI_CONTAINER_NAME", "fixture-admin")
    monkeypatch.setattr(launcher.docker, "from_env", lambda **_: obj)
    return obj


def launch(op="detect", *, read_only=True):
    request = {"op": op, "proof_key": SAMPLE}
    if op in launcher.MUTATIONS:
        request["run_id"] = "a" * 32
    return launcher.run_helper(request,
                              paths=launcher.HostPaths("/etc/asterisk", "/run/asterisk/asterisk.ctl"),
                              ids=launcher.HostIds(991, 990), read_only=read_only)


@pytest.mark.parametrize("op,ro", [("detect", True), ("write_ari_user", False), ("check_access", False)])
def test_fixed_image_argv_mounts_and_private_stdin(daemon, op, ro):
    assert asyncio.run(launch(op, read_only=ro)) == {"ok": True}
    spec = daemon.spec
    assert spec["image"] == DIGEST and spec["entrypoint"] == ["python", "-I", "-m", "pbx_helper"]
    assert spec["command"] == [] and spec["stdin_open"] and not spec.get("tty")
    assert spec["network_mode"] == "none" and spec["read_only"] and spec["cap_drop"] == ["ALL"]
    assert spec["security_opt"] == ["no-new-privileges"] and spec["auto_remove"]
    assert spec["user"] == "991:990" and spec["mem_limit"] and spec["pids_limit"] > 0
    assert not spec.get("volumes") and not spec.get("environment")
    assert spec["labels"] == ({launcher.WRITER_LABEL: "a" * 32} if op in launcher.MUTATIONS else {})
    assert spec["log_config"]["Type"] == "none" and SAMPLE not in str(spec)
    assert [(m["Type"], m["Source"], m["Target"], m["ReadOnly"]) for m in spec["mounts"]] == [
        ("bind", "/etc/asterisk", "/etc/asterisk", ro),
        ("bind", "/run/asterisk/asterisk.ctl", "/run/asterisk/asterisk.ctl", True),
    ]
    assert "noexec" in spec["tmpfs"]["/var/lib/ava-pbx-run"]
    expected_request = {"op": op, "proof_key": SAMPLE}
    if op in launcher.MUTATIONS:
        expected_request["run_id"] = "a" * 32
    assert json.loads(daemon.payload) == expected_request


def test_missing_bind_source_is_reported_without_creation(daemon, tmp_path):
    path = tmp_path / "missing"
    def reject(**kw):
        assert all(m["Type"] == "bind" for m in kw["mounts"])
        raise docker.errors.APIError("invalid mount config: bind source path does not exist")
    daemon.create = reject
    result = asyncio.run(launcher.run_helper({"op": "detect"},
                         paths=launcher.HostPaths(str(path), "/run/asterisk/asterisk.ctl"),
                         ids=launcher.HostIds(991, 990), read_only=True))
    assert result["error"] == "host_path_missing" and not path.exists()


def test_unresolved_image_or_missing_package_never_selects_another_image(daemon):
    daemon.self_attrs["Image"] = "admin_ui:latest"
    assert asyncio.run(launch())["error"] == "admin_image_unavailable"
    assert daemon.spec is None
    daemon.self_attrs["Image"] = DIGEST
    daemon.reply = (2, b"/usr/local/bin/python: No module named pbx_helper\n")
    assert asyncio.run(launch())["error"] == "helper_package_missing"


def test_deadline_kills_and_discards_diagnostics(daemon, monkeypatch):
    daemon.delay = 0.12
    monkeypatch.setattr(launcher, "TIME_LIMIT", 0.05)
    assert asyncio.run(launch())["error"] == "helper_timeout" and daemon.killed
    daemon.delay = 0
    daemon.reply = (2, SAMPLE.encode())
    assert SAMPLE not in str(asyncio.run(launch()))


def test_event_loop_can_advance_while_helper_runs(daemon):
    daemon.delay = 0.08
    async def exercise():
        task = asyncio.create_task(launch())
        await asyncio.sleep(0.02)
        assert not task.done()
        assert (await task)["ok"]
    asyncio.run(exercise())


def test_isolated_interpreter_can_import_packaged_helper():
    recipe = (Path(__file__).resolve().parents[3] / "Dockerfile").read_text()
    assert "COPY admin_ui/backend/pbx_helper/ /usr/local/lib/python3.11/site-packages/pbx_helper/" in recipe


@pytest.mark.parametrize("op", ["probe_socket", "socket_settings"])
def test_socket_discovery_never_mounts_the_host_config(daemon, op):
    result = asyncio.run(launcher.run_helper({"op": op},
        paths=launcher.HostPaths(None, "/srv/pbx/asterisk.ctl"),
        ids=launcher.HostIds(65534, 65534), read_only=True))
    assert result["ok"] and [m["Source"] for m in daemon.spec["mounts"]] == ["/srv/pbx/asterisk.ctl"]


def test_private_target_read_is_attached_with_no_docker_log_consumer(daemon):
    daemon.reply = (1, json.dumps({"ok": True, "result": {"bytes_b64": SAMPLE}}).encode())
    result = asyncio.run(launch("read_target"))
    assert result["result"]["bytes_b64"] == SAMPLE
    assert daemon.spec["log_config"] == {"Type": "none", "Config": {}}
    assert not hasattr(daemon.helper, "logs")


@pytest.mark.parametrize("op,config,uid,ro", [
    ("detect", None, 991, True), ("probe_socket", "/etc/asterisk", 991, True),
    ("detect", "/", 991, True), ("write_dialplan", "/etc/asterisk", 991, True),
    ("detect", "/etc/asterisk", 991, False), ("socket_settings", None, 0, True),
    ("arbitrary", "/etc/asterisk", 991, True),
])
def test_invalid_request_never_creates_a_container(daemon, op, config, uid, ro):
    result = asyncio.run(launcher.run_helper({"op": op},
        paths=launcher.HostPaths(config, "/run/asterisk/asterisk.ctl"),
        ids=launcher.HostIds(uid, 990), read_only=ro))
    assert result["error"] == "invalid_request" and daemon.spec is None


def test_installed_docker_sdk_exchanges_private_bytes_via_unix_attach(monkeypatch):
    from tempfile import TemporaryDirectory
    from http.server import BaseHTTPRequestHandler
    from socketserver import ThreadingUnixStreamServer

    observed = {"paths": [], "payload": None}
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def reply(self, data, status=200):
            raw = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            observed["paths"].append(self.path)
            if self.path.endswith("/version"):
                self.reply({"ApiVersion": "1.45"})
            elif self.path.endswith("/containers/fixture-admin/json"):
                self.reply({"Id": "admin", "Image": DIGEST, "State": {"Running": True}})
            elif self.path.endswith("/containers/helper/json"):
                self.reply({"Id": "helper"})
            else:
                self.reply({}, 404)

        def do_POST(self):
            observed["paths"].append(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if "/containers/create" in self.path:
                observed["create"] = json.loads(body)
                self.reply({"Id": "helper"}, 201)
            elif "/attach?" in self.path:
                self.send_response(101)
                self.send_header("Connection", "Upgrade")
                self.send_header("Upgrade", "tcp")
                self.end_headers()
                observed["payload"] = json.loads(self.rfile.read())
                data = b'{"ok":true,"result":{"bytes_b64":"private-attachment-fixture"}}'
                self.wfile.write(struct.pack(">BxxxI", 1, len(data)) + data)
                self.wfile.flush()
                self.close_connection = True
            elif self.path.endswith("/start"):
                self.reply({})
            else:
                self.reply({}, 404)

    with TemporaryDirectory(dir="/tmp") as directory, ThreadingUnixStreamServer(
        str(Path(directory) / "sock"), Handler
    ) as service:
        address = service.server_address
        service.daemon_threads = True
        worker = threading.Thread(target=service.serve_forever, daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("AAVA_ADMIN_UI_CONTAINER_NAME", "fixture-admin")
            monkeypatch.setenv("DOCKER_HOST", "unix://" + address)
            monkeypatch.delenv("DOCKER_TLS_VERIFY", raising=False)
            got = asyncio.run(launch("read_target"))
        finally:
            service.shutdown()
            worker.join()
    assert got == {"ok": True, "result": {"bytes_b64": "private-attachment-fixture"}}
    assert observed["payload"]["proof_key"] == SAMPLE
    assert SAMPLE not in str(observed["create"])
    assert observed["create"]["HostConfig"]["LogConfig"]["Type"] == "none"
    assert not any("/logs" in path for path in observed["paths"])


def test_deadline_interrupts_a_stalled_start_before_reading_output(daemon, monkeypatch):
    monkeypatch.setattr(launcher, "TIME_LIMIT", 0.08)
    interrupted = threading.Event()
    daemon.helper.start = lambda: interrupted.wait(1)
    def kill():
        daemon.killed = True
        interrupted.set()
    daemon.helper.kill = kill
    started = time.monotonic()
    try:
        assert asyncio.run(launch())["error"] == "helper_timeout"
        assert time.monotonic() - started < 0.8
    finally:
        daemon.server.close()


@pytest.mark.parametrize("cfg,sock", [
    (None, "/var/run/docker.sock"), (None, "/run/docker.sock"),
    (None, "/srv/private/runtime-control.sock"),
    ("/srv/private", "/run/asterisk/asterisk.ctl"),
])
def test_running_admin_docker_socket_cannot_be_mounted_even_under_another_name(daemon, cfg, sock):
    daemon.self_attrs["Mounts"] = [{"Type": "bind", "Source": "/srv/private/runtime-control.sock",
                                   "Destination": "/var/run/docker.sock"}]
    result = asyncio.run(launcher.run_helper({"op": "detect" if cfg else "probe_socket"},
        paths=launcher.HostPaths(cfg, sock), ids=launcher.HostIds(991, 990), read_only=True))
    assert result == {"ok": False, "error": "unsafe_host_path"}
    assert daemon.spec is None


def test_registration_read_is_socket_only_and_cannot_request_write_mode(daemon):
    paths = launcher.HostPaths(None, "/run/asterisk/asterisk.ctl")
    ids = launcher.HostIds(991, 990)
    assert asyncio.run(
        launcher.run_helper(
            {"op": "registrations"}, paths=paths, ids=ids, read_only=False
        )
    ) == {"ok": False, "error": "invalid_request"}
    assert daemon.spec is None
    assert asyncio.run(
        launcher.run_helper(
            {"op": "registrations"}, paths=paths, ids=ids, read_only=True
        )
    ) == {"ok": True}
    spec = daemon.spec
    assert [(m["Target"], m["ReadOnly"]) for m in spec["mounts"]] == [
        ("/run/asterisk/asterisk.ctl", True)
    ]
    assert spec["network_mode"] == "none" and spec["read_only"] is True
    assert spec["cap_drop"] == ["ALL"] and spec["security_opt"] == ["no-new-privileges"]
    assert (
        spec["entrypoint"] == ["python", "-I", "-m", "pbx_helper"]
        and spec["command"] == []
    )
    assert spec["log_config"]["Type"] == "none"
    assert json.loads(daemon.payload) == {"op": "registrations"}


@pytest.mark.parametrize('op,config',[('curated_execute','/etc/asterisk'),('endpoint_execute',None)])
def test_curated_mutation_is_labelled_but_never_mounts_writable_config(daemon,op,config):
    reply=asyncio.run(launcher.run_helper({'op':op,'run_id':'a'*32},
        paths=launcher.HostPaths(config,'/run/asterisk/asterisk.ctl'),ids=launcher.HostIds(991,990),read_only=False))
    assert reply=={'ok':True}
    assert daemon.spec['labels']=={launcher.WRITER_LABEL:'a'*32}
    assert all(m['ReadOnly'] is True for m in daemon.spec['mounts'])
    assert daemon.spec['read_only'] is True and daemon.spec['network_mode']=='none'
    assert len(daemon.spec['mounts'])==(2 if config else 1)
    with pytest.raises(launcher.Unavailable):
        launcher._run({'op':op,'run_id':'a'*32},launcher.HostPaths(config,'/run/asterisk/asterisk.ctl'),launcher.HostIds(991,990),True)

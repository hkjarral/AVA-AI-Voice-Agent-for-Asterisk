"""Offline operator package checks. The real Compose resolver never starts a service."""

import json
import os
from pathlib import Path
import shutil
import runpy
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_whatsapp_profile_is_optional_and_isolates_native_server_from_signed_bridge():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    overlay = yaml.safe_load((ROOT / "docker-compose.whatsapp.yml").read_text())
    assert set(overlay["services"]) == {
        "evolution-api",
        "whatsapp-db",
        "whatsapp-cache",
    }
    for service in overlay["services"].values():
        assert service["profiles"] == ["whatsapp"] and "@sha256:" in service["image"]
        assert not {"ports", "privileged", "network_mode", "devices"} & service.keys()
        assert "bot_bridge" not in service["networks"]
    assert base["networks"]["whatsapp_client"]["internal"] is True
    assert "whatsapp_client" in base["services"]["ava_bot"]["networks"]
    assert all(
        "whatsapp_client" not in (s.get("networks") or {})
        for n, s in base["services"].items()
        if n != "ava_bot"
    )
    assert overlay["networks"]["whatsapp_data"]["internal"] is True
    assert set(overlay["services"]["whatsapp-db"]["networks"]) == {"whatsapp_data"}
    assert set(overlay["services"]["whatsapp-cache"]["networks"]) == {"whatsapp_data"}
    assert set(overlay["services"]["evolution-api"]["networks"]) == {
        "whatsapp_client",
        "whatsapp_data",
        "whatsapp_egress",
    }


def test_private_setup_and_real_compose_resolution_without_a_daemon(tmp_path):
    private = tmp_path / "private"
    project = tmp_path / "project"
    project.mkdir()
    for name in ("docker-compose.yml", "docker-compose.whatsapp.yml"):
        shutil.copyfile(ROOT / name, project / name)
    (project / ".env").write_text("COMPOSE_PROJECT_NAME=fixture_whatsapp\n")
    tool = [
        sys.executable,
        str(ROOT / "scripts" / "optional-whatsapp.py"),
        "--state-dir",
        str(private),
    ]
    first = subprocess.run([*tool, "init"], capture_output=True, text=True, check=True)
    key = (
        (private / "evolution.env")
        .read_text()
        .split("AUTHENTICATION_API_KEY=")[1]
        .splitlines()[0]
    )
    assert len(key) >= 32 and key not in first.stdout + first.stderr
    assert private.stat().st_mode & 0o077 == 0
    for file in private.iterdir():
        assert file.stat().st_mode & 0o077 == 0
    original = (private / "postgres.env").read_text()
    subprocess.run([*tool, "init"], capture_output=True, check=True)
    assert (private / "postgres.env").read_text() == original
    binary = shutil.which("docker-compose")
    if not binary and not shutil.which("docker"):
        pytest.skip("Compose CLI unavailable")
    compose = [binary] if binary else ["docker", "compose"]
    if subprocess.run([*compose, "version"], capture_output=True).returncode:
        pytest.skip("Compose CLI unavailable")
    env = {**os.environ, "AVA_WHATSAPP_STATE_DIR": str(private)}

    def model(*args):
        out = subprocess.check_output(
            [
                *compose,
                "-f",
                "docker-compose.yml",
                "-f",
                "docker-compose.whatsapp.yml",
                *args,
                "config",
                "--format",
                "json",
            ],
            cwd=project,
            env=env,
        )
        return json.loads(out)

    env["AVA_WHATSAPP_STATE_DIR"] = str(tmp_path / "unconfigured")
    default = model()
    env["AVA_WHATSAPP_STATE_DIR"] = str(private)
    assert "evolution-api" not in default["services"]
    enabled = model("--profile", "ava-bot", "--profile", "whatsapp")
    assert enabled["name"] == "fixture_whatsapp"
    assert (
        enabled["services"]["evolution-api"]["environment"]["AUTHENTICATION_API_KEY"]
        == key
    )
    assert all(
        key not in repr(s)
        for n, s in enabled["services"].items()
        if n != "evolution-api"
    )


def test_only_explicit_local_commands_touch_the_operator_project_and_instance_key_stays_private(
    tmp_path,
):
    private = tmp_path / "private"
    commands = tmp_path / "actions.jsonl"
    docker = tmp_path / "docker"
    docker.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys
args=sys.argv[1:]
record={'operation':next(i for i in ('up','stop','exec') if i in args),'project':os.environ['COMPOSE_PROJECT_NAME']}
if record['operation']=='exec':
    payload=json.load(sys.stdin)
    key=(pathlib.Path(os.environ['AVA_WHATSAPP_STATE_DIR'])/'frontdesk.key').read_text().strip()
    assert key==payload['token'] and key not in repr(args)
    assert 'AUTHENTICATION_API_KEY' in args[-1] and payload['integration']=='WHATSAPP-BAILEYS'
    record['events']=sorted(payload['websocket']['events'])
    print('Private native response must stay hidden')
else:
    record['services']=args[-3:]
with open(os.environ['FIXTURE_COMPOSE_ACTIONS'],'a') as out:out.write(json.dumps(record)+'\\n')
""")
    docker.chmod(0o700)
    env = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "COMPOSE_PROJECT_NAME": "fixture_whatsapp",
        "FIXTURE_COMPOSE_ACTIONS": str(commands),
    }
    tool = [
        sys.executable,
        str(ROOT / "scripts" / "optional-whatsapp.py"),
        "--state-dir",
        str(private),
    ]
    subprocess.run([*tool, "init"], env=env, capture_output=True, check=True)
    assert not commands.exists()
    for args in (
        ["start"],
        ["create-instance", "frontdesk"],
        ["create-instance", "frontdesk"],
        ["stop"],
    ):
        result = subprocess.run(
            [*tool, *args], env=env, capture_output=True, text=True, check=True
        )
        assert "Private native response" not in result.stdout + result.stderr
    receipts = [json.loads(line) for line in commands.read_text().splitlines()]
    assert [r["operation"] for r in receipts] == ["up", "exec", "exec", "stop"]
    assert all(r["project"] == "fixture_whatsapp" for r in receipts)
    assert (
        receipts[0]["services"]
        == receipts[-1]["services"]
        == ["evolution-api", "whatsapp-db", "whatsapp-cache"]
    )
    assert receipts[1]["events"] == [
        "CONNECTION_UPDATE",
        "GROUPS_UPSERT",
        "GROUP_PARTICIPANTS_UPDATE",
        "MESSAGES_UPSERT",
        "QRCODE_UPDATED",
    ]
    assert (private / "frontdesk.key").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("scenario", ["new", "repeated", "claimed"])
def test_native_instance_provisioner_uses_only_its_requested_scopes(tmp_path, scenario):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node CLI unavailable")
    program = runpy.run_path(str(ROOT / "scripts" / "optional-whatsapp.py"))[
        "CREATE_INSTANCE"
    ]
    transport = tmp_path / "transport.cjs"
    transport.write_text("""
const assert = require('node:assert/strict');
const fs = require('node:fs');
global.fetch = async (address, options) => {
    const url = new URL(address);
    assert.equal(url.origin, 'http://127.0.0.1:8080');
    fs.appendFileSync(process.env.TEST_CALLS, url.pathname + '\\n');
    if (url.pathname === '/instance/fetchInstances') {
        assert.equal(options.headers.apikey, 'fixture-instance');
        assert.equal(url.searchParams.get('instanceName'), 'frontdesk');
        if (process.env.TEST_SCENARIO === 'repeated') {
            return {ok:true, json:async()=>[{name:'frontdesk',integration:'WHATSAPP-BAILEYS'}]};
        }
        return {ok:false,status:401};
    }
    if (url.pathname === '/websocket/set/frontdesk') {
        assert.equal(options.method, 'POST');
        assert.equal(options.headers.apikey, 'fixture-instance');
        assert.deepEqual(JSON.parse(options.body), {websocket:{enabled:true,events:['GROUPS_UPSERT']}});
        return {ok:true};
    }
    assert.equal(url.pathname, '/instance/create');
    assert.equal(options.method, 'POST');
    assert.equal(options.headers.apikey, 'fixture-global');
    assert.equal(JSON.parse(options.body).token, 'fixture-instance');
    return {ok:process.env.TEST_SCENARIO === 'new'};
};
""")
    calls = tmp_path / "calls"
    result = subprocess.run(
        [node, "-r", str(transport), "-e", program],
        input=json.dumps(
            {
                "instanceName": "frontdesk",
                "token": "fixture-instance",
                "integration": "WHATSAPP-BAILEYS",
                "websocket": {"enabled": True, "events": ["GROUPS_UPSERT"]},
            }
        ),
        env={
            **os.environ,
            "AUTHENTICATION_API_KEY": "fixture-global",
            "TEST_SCENARIO": scenario,
            "TEST_CALLS": str(calls),
        },
        capture_output=True,
        text=True,
    )
    assert calls.read_text().splitlines() == ["/instance/fetchInstances"] + (
        ["/websocket/set/frontdesk"] if scenario == "repeated" else ["/instance/create"]
    )
    assert result.returncode == (1 if scenario == "claimed" else 0)
    assert result.stdout == result.stderr == ""


def _project_copy(tmp_path):
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "data").mkdir()
    shutil.copyfile(ROOT / "scripts" / "optional-whatsapp.py", project / "scripts" / "optional-whatsapp.py")
    return project


def _init(project, state):
    return subprocess.run(
        [sys.executable, str(project / "scripts" / "optional-whatsapp.py"), "--state-dir", str(state), "init"],
        capture_output=True,
        text=True,
    )


def test_only_the_project_data_whatsapp_directory_is_allowed_inside_the_project(tmp_path):
    project = _project_copy(tmp_path)
    state = project / "data" / "whatsapp"
    assert _init(project, state).returncode == 0
    assert state.stat().st_mode & 0o777 == 0o700
    assert {f.name for f in state.iterdir()} == {"evolution.env", "postgres.env"}
    assert all(f.stat().st_mode & 0o077 == 0 for f in state.iterdir())
    for refused in (project / "data" / "other", project / "data", project / "whatsapp"):
        result = _init(project, refused)
        assert result.returncode and "outside the project" in result.stderr
        assert not refused.exists() or refused == project / "data"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    linked = _project_copy(tmp_path / "linked")
    (linked / "data" / "whatsapp").symlink_to(elsewhere)
    assert "symbolic links" in _init(linked, linked / "data" / "whatsapp").stderr
    moved = _project_copy(tmp_path / "moved")
    (moved / "data").rmdir()
    (moved / "data").symlink_to(tmp_path / "elsewhere")
    assert "symbolic links" in _init(moved, moved / "data" / "whatsapp").stderr
    assert not any(elsewhere.iterdir())


def test_root_hands_the_project_state_and_instance_key_to_the_admin_user(tmp_path):
    from unittest import mock

    project = _project_copy(tmp_path)
    tool = runpy.run_path(str(project / "scripts" / "optional-whatsapp.py"))
    state = project / "data" / "whatsapp"
    with mock.patch.object(os, "getuid", return_value=0), mock.patch.object(os, "chown") as chown:
        tool["give_to_admin"](state, state / "ava.key")
        tool["give_to_admin"](tmp_path / "private", tmp_path / "private" / "ava.key")
        assert tool["owners"](state) == {0, 1000} and tool["owners"](tmp_path / "private") == {0}
    chown.assert_called_once_with(state / "ava.key", 1000, 1000, follow_symlinks=False)


def test_the_project_whatsapp_state_directory_is_never_committed():
    for name in ("evolution.env", "postgres.env", "ava.key"):
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "-q", "data/whatsapp/" + name], cwd=ROOT
        )
        assert result.returncode == 0, name


def test_write_private_is_0600_even_with_permissive_umask(tmp_path):
    module = runpy.run_path(str(ROOT / 'scripts/optional-whatsapp.py'))
    path = tmp_path / 'credentials.env'
    previous = os.umask(0o022)
    try:
        module['write_private'](path, 'SYNTHETIC=fixture-only\n')
    finally:
        os.umask(previous)
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        module['write_private'](path, 'replacement')
    assert path.read_text() == 'SYNTHETIC=fixture-only\n'


def test_write_private_cleans_up_failed_new_write_without_touching_existing(tmp_path):
    module = runpy.run_path(str(ROOT / 'scripts/optional-whatsapp.py'))
    path = tmp_path / 'credentials.env'
    with pytest.raises(UnicodeEncodeError):
        module['write_private'](path, 'not-ascii-\N{SNOWMAN}')
    assert not path.exists()
    assert not list(tmp_path.iterdir())


def test_write_private_removes_partial_file_after_io_failure(tmp_path, monkeypatch):
    module = runpy.run_path(str(ROOT / 'scripts/optional-whatsapp.py'))
    path = tmp_path / 'credentials.env'
    monkeypatch.setattr(os, 'write', lambda *args: (_ for _ in ()).throw(OSError('synthetic write failure')))
    with pytest.raises(OSError, match='synthetic write failure'):
        module['write_private'](path, 'SYNTHETIC=fixture-only\n')
    assert not path.exists()
    assert not list(tmp_path.iterdir())


def test_private_parent_requires_operator_owner_mode_and_no_symlink(tmp_path):
    tool = runpy.run_path(str(ROOT / 'scripts' / 'optional-whatsapp.py'))
    parent = tmp_path / 'credentials'
    parent.mkdir(mode=0o700)
    tool['require_private'](parent, directory=True)
    assert parent.stat().st_uid == os.getuid()
    assert parent.stat().st_mode & 0o777 == 0o700
    parent.chmod(0o755)
    with pytest.raises(ValueError):
        tool['require_private'](parent, directory=True)
    parent.chmod(0o700)
    with pytest.raises(ValueError):
        tool['require_private'](parent, directory=True, allowed={os.getuid() + 12345})
    link = tmp_path / 'linked'
    link.symlink_to(parent, target_is_directory=True)
    with pytest.raises(ValueError):
        tool['require_private'](link, directory=True)


def test_write_private_rechecks_parent_after_write_and_cleans_partial(tmp_path, monkeypatch):
    tool = runpy.run_path(str(ROOT / 'scripts' / 'optional-whatsapp.py'))
    path = tmp_path / 'credentials.env'
    original = os.fsync
    def loosen_parent(fd):
        original(fd)
        tmp_path.chmod(0o755)
    monkeypatch.setattr(os, 'fsync', loosen_parent)
    try:
        with pytest.raises(ValueError):
            tool['write_private'](path, 'SYNTHETIC=fixture-only\n')
        assert not path.exists()
    finally:
        tmp_path.chmod(0o700)


def test_write_private_refuses_symlink_and_insecure_parent_before_creation(tmp_path):
    tool = runpy.run_path(str(ROOT / 'scripts' / 'optional-whatsapp.py'))
    target = tmp_path / 'existing'
    target.write_text('keep')
    link = tmp_path / 'credentials.env'
    link.symlink_to(target)
    with pytest.raises(FileExistsError):
        tool['write_private'](link, 'replacement')
    assert target.read_text() == 'keep'
    parent = tmp_path / 'public'
    parent.mkdir(mode=0o755)
    with pytest.raises(ValueError):
        tool['write_private'](parent / 'credentials.env', 'replacement')
    assert not list(parent.iterdir())

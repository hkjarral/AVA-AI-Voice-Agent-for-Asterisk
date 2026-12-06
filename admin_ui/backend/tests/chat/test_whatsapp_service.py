"""The local WhatsApp service run, its groups list and the server-filled channel settings."""
import json
import os
import threading

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services.principal import Principal
from services.route_policy import enforce, get_principal

ADMIN = Principal("user", "account-fixture", "operator", frozenset({"config.approve"}), True)
URL = "/api/chat/bot/channels/whatsapp"
KEY = "ab" * 32


class Container:
    def __init__(self, status="running", rows=None, code=0):
        self.status, self.rows, self.code, self.calls = status, rows, code, []

    def exec_run(self, cmd, **options):
        self.calls.append(cmd)
        return self.code, json.dumps(self.rows).encode()


@pytest.fixture
def site(tmp_path, monkeypatch):
    from api.chat_whatsapp import router
    from services import whatsapp_service

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    project = tmp_path / "project"
    (project / "data" / "whatsapp").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setenv("PROJECT_ROOT", str(project))
    monkeypatch.setattr(whatsapp_service, "_run", {"action": None, "error": None})
    state = {"container": None, "runs": [], "gate": threading.Event(), "result": (0, "")}
    state["gate"].set()

    def updater(command):
        state["runs"].append(command)
        state["gate"].wait(5)
        if isinstance(state["result"], Exception):
            raise state["result"]
        return state["result"]

    def container():
        if isinstance(state["container"], Exception):
            raise whatsapp_service.Unavailable
        return state["container"]

    monkeypatch.setattr(whatsapp_service, "_updater", updater)
    monkeypatch.setattr(whatsapp_service, "_container", container)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: ADMIN
    return TestClient(app), state, project / "data" / "whatsapp"


def finish():
    for thread in threading.enumerate():
        if thread.name == "whatsapp-service":
            thread.join(5)


def write_key(directory, mode=0o600, value=KEY):
    path = directory / "ava.key"
    path.write_text(value + "\n")
    path.chmod(mode)
    return path


def test_start_runs_the_fixed_script_once_and_reports_each_state(site):
    client, state, directory = site
    assert client.get(URL + "/service").json() == {"state": "absent", "instance": None, "error": None}
    state["gate"].clear()
    started = client.post(URL + "/service", json={"action": "start"})
    assert started.status_code == 200 and started.json() == {"state": "starting"}
    assert client.get(URL + "/service").json()["state"] == "starting"
    assert client.post(URL + "/service", json={"action": "stop"}).status_code == 409
    state["container"] = Container()
    write_key(directory)
    state["gate"].set()
    finish()
    assert client.get(URL + "/service").json() == {"state": "running", "instance": "ava", "error": None}
    [command] = state["runs"]
    assert '--state-dir "$PROJECT_ROOT/data/whatsapp"' in command
    assert command.index(" init;") < command.index(" start;") < command.index("create-instance ava")
    assert KEY not in command
    stopped = client.post(URL + "/service", json={"action": "stop"})
    assert stopped.json() == {"state": "stopping"}
    finish()
    assert state["runs"][-1].endswith("stop")
    assert client.post(URL + "/service", json={"action": "restart"}).status_code == 422


@pytest.mark.parametrize("result,error", [((1, "private output"), "script_failed"),
                                          (RuntimeError("no socket"), "docker_unavailable")])
def test_failed_runs_are_reported_until_the_next_run(site, result, error):
    client, state, _ = site
    state["result"] = result
    client.post(URL + "/service", json={"action": "start"})
    finish()
    body = client.get(URL + "/service").json()
    assert body == {"state": "failed", "instance": None, "error": error}
    assert "private output" not in json.dumps(body)
    state["result"] = (0, "")
    client.post(URL + "/service", json={"action": "start"})
    finish()
    assert client.get(URL + "/service").json()["state"] == "absent"


def test_unreadable_docker_is_reported_and_storage_is_required(site, monkeypatch):
    client, state, _ = site
    state["container"] = RuntimeError()
    assert client.get(URL + "/service").json() == {"state": "failed", "instance": None, "error": "docker_unavailable"}
    monkeypatch.delenv("AAVA_ADMIN_STATE_DIR")
    assert client.post(URL + "/service", json={"action": "start"}).status_code == 503
    assert not state["runs"]


def test_groups_lists_ids_titles_and_counts_without_participants(site):
    client, state, directory = site
    assert client.get(URL + "/groups").status_code == 409
    write_key(directory)
    state["container"] = Container(rows=[
        {"id": "120363000000000101@g.us", "subject": "Front  desk", "size": 12,
         "participants": [{"id": "15550101002@s.whatsapp.net"}]},
        {"id": "15550101002@s.whatsapp.net", "subject": "direct", "size": 2},
        {"id": "120363000000000102@g.us", "subject": "", "size": "3"},
        "junk",
    ])
    reply = client.get(URL + "/groups")
    assert reply.status_code == 200
    assert reply.json() == {"groups": [
        {"group_id": "120363000000000101@g.us", "title": "Front desk", "members": 12},
        {"group_id": "120363000000000102@g.us", "title": None, "members": None},
    ]}
    assert "15550101002" not in reply.text
    [command] = state["container"].calls
    assert command[:2] == ["node", "-e"] and "getParticipants=false" in command[2]
    assert KEY not in command[2] and "AUTHENTICATION_API_KEY" in command[2]
    state["container"].code = 1
    assert client.get(URL + "/groups").status_code == 503
    state["container"] = Container(status="exited")
    assert client.get(URL + "/groups").status_code == 409


def test_fill_completes_only_a_local_linked_device_setup(site):
    from services import whatsapp_service

    _, _, directory = site
    ui = {"expected": 3, "enabled": True, "mode": "WHATSAPP-BAILEYS", "sending_number": "15550101001",
          "risk_acknowledged": True, "self_mode": True}
    assert whatsapp_service.fill_settings(ui) == ui
    write_key(directory)
    assert whatsapp_service.fill_settings(ui) == {**ui, "url": "http://evolution-api:8080", "instance": "ava",
                                                  "api_key": KEY}
    for kept in ({**ui, "url": "https://evolution.invalid"}, {**ui, "mode": "WHATSAPP-BUSINESS"},
                 {"expected": 3, "enabled": False}):
        assert whatsapp_service.fill_settings(kept) == kept
    assert whatsapp_service.fill_settings(ui, {"url": "https://evolution.invalid"}) == ui
    assert whatsapp_service.fill_settings(ui, {"url": "http://evolution-api:8080"})["api_key"] == KEY
    write_key(directory, mode=0o644)
    assert whatsapp_service.instance_key() is None
    os.unlink(directory / "ava.key")
    elsewhere = write_key(directory.parent, value=KEY)
    os.symlink(elsewhere, directory / "ava.key")
    assert whatsapp_service.instance_key() is None


def test_self_mode_is_a_saved_channel_setting_sent_to_the_bot(tmp_path, monkeypatch):
    from services import bot_control, chat_channels
    from services.accounts import AccountStore
    from .installations import activate

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    store = AccountStore()
    owner = store.create("channel-operator", "fixture-password", "admin", ()).id
    activate(store)
    saved = chat_channels.configure("whatsapp", {
        "expected": 0, "enabled": True, "url": "http://evolution-api:8080", "instance": "ava",
        "mode": "WHATSAPP-BAILEYS", "sending_number": "15550101001", "api_key": KEY,
        "risk_acknowledged": True, "self_mode": True}, actor=owner)
    assert saved["self_mode"] is True and KEY not in repr(saved)
    config = bot_control.control({"op": "handshake", "api_version": 2, "supported_channels": ["whatsapp"]})
    assert config["channels"]["whatsapp"]["self_mode"] is True
    with pytest.raises(ValueError):
        chat_channels.configure("whatsapp", {"expected": 1, "self_mode": "yes"}, actor=owner)


def test_guided_put_is_filled_from_the_local_service_and_reaches_the_bot(tmp_path, monkeypatch):
    import auth
    from api import chat
    from services import bot_control
    from services.accounts import AccountStore
    from .installations import activate

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    state = tmp_path / "project" / "data" / "whatsapp"
    state.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path / "project"))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    admin = store.create("channel-operator", "fixture-password", "admin", ())
    activate(store)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: Principal(
        "user", admin.id, admin.username, frozenset(admin.capabilities), True)
    client = TestClient(app)
    view = lambda: client.get("/api/chat/bot").json()["channels"]["whatsapp"]
    handshake = lambda: bot_control.control(
        {"op": "handshake", "api_version": 2, "supported_channels": ["whatsapp"]})["channels"]["whatsapp"]
    ui = {"enabled": True, "mode": "WHATSAPP-BAILEYS", "sending_number": "15550101001",
          "risk_acknowledged": True, "self_mode": True}

    # Before the service has stored its key there is nothing to fill: enabling is refused.
    assert client.put(URL, json={"expected": 0, **ui}).status_code == 422
    write_key(state)
    response = client.put(URL, json={"expected": 0, **ui})
    assert response.status_code == 200 and KEY not in response.text
    shown = view()
    assert (shown["url"], shown["instance"], shown["api_key_set"], shown["self_mode"]) == (
        "http://evolution-api:8080", "ava", True, True)
    assert KEY not in client.get("/api/chat/bot").text
    sent = handshake()
    assert (sent["url"], sent["instance"], sent["api_key"], sent["self_mode"]) == (
        "http://evolution-api:8080", "ava", KEY, True)

    # An operator-managed server is never redirected to the local service by a later edit.
    remote = "remote-instance-key"
    assert client.put(URL, json={"expected": view()["generation"], "url": "https://evolution.invalid",
                                 "instance": "frontdesk", "api_key": remote, **ui}).status_code == 200
    assert client.put(URL, json={"expected": view()["generation"], **ui,
                                 "sending_number": "15550101009"}).status_code == 200
    sent = handshake()
    assert (sent["url"], sent["instance"], sent["api_key"], sent["sending_number"]) == (
        "https://evolution.invalid", "frontdesk", remote, "15550101009")

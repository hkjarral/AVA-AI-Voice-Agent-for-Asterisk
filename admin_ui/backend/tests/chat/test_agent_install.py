"""Per-service optional installation: the agent beside the bot (AG1-D)."""
from contextlib import closing
import fcntl
import json
import os

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from services import agent_readiness, bot_control, chat_links, host_network_check, update_preflight
from services.accounts import AccountStore
from services.principal import Principal, get_principal
from services.route_policy import enforce

# The agent_install table as Core's agent slice creates it (schema v44).
AGENT_INSTALL = """CREATE TABLE IF NOT EXISTS agent_install(
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, first_bootstrapped_at REAL,
    last_seen_at REAL, health TEXT, api_version INTEGER, install_failure TEXT, generation INTEGER NOT NULL DEFAULT 0)"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from api import chat, system
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "172.31.248.3")
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    admin = store.create("jane.doe", "fixture-password", "admin", ())
    with store.transaction() as db:
        db.execute(AGENT_INSTALL)
        db.execute("INSERT OR IGNORE INTO agent_install(id) VALUES(1)")
    actor = Principal("user", admin.id, admin.username, frozenset(admin.capabilities), True)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.router, prefix="/api/chat")
    app.include_router(chat.summary_router, prefix="/api/ava-bot")
    app.dependency_overrides[get_principal] = lambda: actor
    runs = []

    def runner(host, *, env, command, timeout_sec):
        runs.append(command)
        script = command.rsplit("/", 1)[-1].rstrip('"')
        return outcomes.get(script, (0, "ok"))

    outcomes = {}
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic")
    monkeypatch.setattr(system, "_run_updater_ephemeral", runner)
    monkeypatch.setattr(host_network_check, "check", lambda *a, **k: {"findings": []})
    monkeypatch.setattr(update_preflight, "check", lambda host, services=(): {})
    monkeypatch.setattr(bot_control, "_spawn", lambda function: function())
    return TestClient(app), store, runs, outcomes


def agent(client):
    return client.get("/api/ava-bot/summary").json()["agent"]


def bootstrap(store, *, at=None, health="bootstrapped", version=1):
    at = bot_control._now() if at is None else at
    with store.transaction() as db:
        db.execute("""UPDATE agent_install SET first_bootstrapped_at=coalesce(first_bootstrapped_at,?),last_seen_at=?,
            health=?,api_version=?,install_failure=NULL,generation=generation+1 WHERE id=1""", (at, at, health, version))


def test_install_starts_the_bot_then_the_agent(site):
    client, store, runs, _ = site
    assert agent(client)["status"] == "not_installed"
    res = client.post("/api/chat/bot/retry", json={})
    # The agent installs in the background; the bot's answer does not wait for it.
    assert res.status_code == 200 and res.json() == {"status": "started", "agent": {"status": "installing"}}
    assert runs == ['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"', 'exec bash "$PROJECT_ROOT/scripts/optional-agent.sh"']
    bootstrap(store)
    assert agent(client) == {"status": "online", "install_error": None, "install_error_detail": None,
                             "last_report_at": agent(client)["last_report_at"]}


def test_a_healthy_bot_no_longer_hides_a_missing_agent(site):
    client, store, runs, _ = site
    bot_control.control({"op": "handshake", "api_version": 2})
    res = client.post("/api/chat/bot/retry", json={})
    assert res.json() == {"status": "running", "agent": {"status": "installing"}}
    assert runs == ['exec bash "$PROJECT_ROOT/scripts/optional-agent.sh"']
    bootstrap(store)
    runs.clear()
    # Both running: nothing is started again.
    assert client.post("/api/chat/bot/retry", json={}).json() == {"status": "running", "agent": {"status": "running"}}
    assert runs == []


def test_agent_failure_keeps_the_bot_install_and_names_the_cause(site):
    client, store, runs, outcomes = site
    outcomes["optional-agent.sh"] = (1, "AVA agent did not report ready within 90 seconds.")
    res = client.post("/api/chat/bot/retry", json={})
    assert res.status_code == 200 and res.json()["status"] == "started"
    view = agent(client)
    assert view["status"] == "not_installed" and view["install_error"] == "failed"
    assert view["install_error_detail"] == "AVA agent did not report ready within 90 seconds."
    connection = client.get("/api/ava-bot/summary").json()["connection"]
    assert connection["install_error"] is None
    # Retry covers the agent only once the bot reports.
    bot_control.control({"op": "handshake", "api_version": 2})
    outcomes["optional-agent.sh"] = (0, "AVA agent started.")
    runs.clear()
    assert client.post("/api/chat/bot/retry", json={}).json() == {"status": "running", "agent": {"status": "installing"}}
    assert runs == ['exec bash "$PROJECT_ROOT/scripts/optional-agent.sh"']
    assert agent(client)["install_error"] is None


def test_build_failure_reads_as_the_assistant_image(site):
    client, _, _, outcomes = site
    outcomes["optional-agent.sh"] = (1, "#5 ERROR: failed to solve: exit 2")
    client.post("/api/chat/bot/retry", json={})
    assert agent(client)["install_error_detail"] == "The assistant image could not be built on this server."


def test_bot_failure_does_not_start_the_agent(site):
    client, _, runs, outcomes = site
    outcomes["optional-bot.sh"] = (1, "private output")
    assert client.post("/api/chat/bot/retry", json={}).status_code == 503
    assert runs == ['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"']
    assert agent(client)["status"] == "not_installed" and agent(client)["install_error"] is None


def test_disabled_agent_is_reported_not_failed(site):
    client, _, _, outcomes = site
    outcomes["optional-agent.sh"] = (0, "AVA agent disabled.")
    client.post("/api/chat/bot/retry", json={})
    assert agent(client)["install_error"] == "disabled" and agent(client)["install_error_detail"] is None


def test_detected_host_cause_stops_before_the_script(site, monkeypatch):
    client, _, runs, _ = site
    monkeypatch.setattr(host_network_check, "check", lambda *a, **k: {"findings": [
        {"code": "freepbx_firewall_blocks_bridge", "fixable": True}]})
    bot_control.control({"op": "handshake", "api_version": 2})
    client.post("/api/chat/bot/retry", json={})
    assert runs == []
    assert agent(client)["install_error_detail"] == (
        host_network_check.SENTENCES["freepbx_firewall_blocks_bridge"] + " Select Fix host network.")


def test_stale_storage_marker_names_the_storage_preparation(site, monkeypatch):
    client, _, runs, _ = site
    monkeypatch.setattr(host_network_check, "check", lambda *a, **k: {"findings": [
        {"code": "storage_marker_stale", "fixable": True}]})
    bot_control.control({"op": "handshake", "api_version": 2})
    client.post("/api/chat/bot/retry", json={})
    detail = agent(client)["install_error_detail"]
    assert runs == [] and detail.startswith("Run the storage preparation again")
    assert detail.endswith("cd /synthetic && sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage")


def test_capacity_refusal_is_shown_as_the_preflight_reading(site, monkeypatch):
    client, _, runs, _ = site
    seen = []

    def refuse(host, services=()):
        seen.append(list(services))
        raise HTTPException(409, "The update was refused before it started. This server has 900 MiB of memory available.")

    monkeypatch.setattr(update_preflight, "check", refuse)
    bot_control.control({"op": "handshake", "api_version": 2})
    client.post("/api/chat/bot/retry", json={})
    assert seen == [["ava_agent"]] and runs == []
    assert "900 MiB" in agent(client)["install_error_detail"]


def test_installing_offline_and_incompatible_states(site):
    client, store, _, _ = site
    root = os.environ["AAVA_ADMIN_STATE_DIR"]
    fd = os.open(os.path.join(root, "optional-agent-retry.lock"), os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert agent(client)["status"] == "installing"
        assert bot_control.start_agent_install() == "installing"
        with pytest.raises(bot_control.Stale):
            bot_control.retry_agent_install()
    finally:
        os.close(fd)
    bootstrap(store, at=bot_control._now() - bot_control.AGENT_HEALTH_SECONDS - 1)
    assert agent(client)["status"] == "offline"
    bootstrap(store, version=2)
    assert agent(client)["status"] == "offline"


def test_without_the_agent_wired_the_install_is_bot_only(site, monkeypatch):
    client, _, runs, _ = site
    monkeypatch.delenv("AVA_AGENT_PEER_IP")
    assert client.post("/api/chat/bot/retry", json={}).json() == {"status": "started"}
    assert runs == ['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"']
    assert agent(client)["status"] == "unavailable"


def test_core_without_agent_tables_degrades_quietly(site):
    client, store, runs, _ = site
    with store.transaction() as db:
        db.execute("DROP TABLE agent_install")
    assert agent(client)["status"] == "not_installed"
    assert client.post("/api/chat/bot/retry", json={}).status_code == 200


def test_readiness_probe_waits_for_a_newer_compatible_bootstrap(site, capsys):
    _, store, _, _ = site
    assert agent_readiness.main(["--generation"]) == 0
    before = int(capsys.readouterr().out)
    assert agent_readiness.main(["--after", str(before)]) == agent_readiness.WAITING
    bootstrap(store, health="incompatible", version=2)
    assert agent_readiness.main(["--after", str(before)]) == agent_readiness.INCOMPATIBLE
    bootstrap(store)
    assert agent_readiness.main(["--after", str(before)]) == agent_readiness.READY
    assert agent_readiness.main(["--after", "x"]) == 2


def test_readiness_probe_without_state_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "absent"))
    assert agent_readiness.generation() == 0
    assert agent_readiness.state_after(0) == agent_readiness.WAITING


def test_update_refresh_outcomes_are_recorded_per_service(site):
    import io
    from services import optional_install_record
    client, *_ = site
    summary = lambda: client.get("/api/ava-bot/summary").json()
    assert optional_install_record.main(["agent", "1"], io.StringIO("AVA agent did not report ready within 90 seconds.")) == 0
    assert summary()["agent"]["install_error_detail"] == "AVA agent did not report ready within 90 seconds."
    assert summary()["connection"]["install_error"] is None
    assert optional_install_record.main(["bot", "1"], io.StringIO("#5 ERROR: failed to solve: exit 2")) == 0
    assert summary()["connection"]["install_error_detail"] == "The bot image could not be built on this server."
    optional_install_record.main(["agent", "0"], io.StringIO("AVA agent started."))
    optional_install_record.main(["bot", "0"], io.StringIO("AVA Bot started."))
    assert summary()["agent"]["install_error"] is None and summary()["connection"]["install_error"] is None
    assert optional_install_record.main(["engine", "0"], io.StringIO("")) == 2

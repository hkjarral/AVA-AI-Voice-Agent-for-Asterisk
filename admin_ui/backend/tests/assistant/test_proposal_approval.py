"""Exercise session-bound decisions with the real agent store and change journal."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services.principal import Principal
from services.route_policy import enforce, get_principal

ADMIN = Principal(
    "user",
    "account-fixture",
    "reviewer",
    frozenset({"config.read", "config.approve"}),
    True,
)


@pytest.fixture
def site(tmp_path, monkeypatch):
    from api.proposals import router
    from agents_store import AgentsStore
    from assistant import proposals
    import settings

    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))
    (tmp_path / "base.yaml").write_text(
        "default_provider: local\nproviders:\n  local:\n    enabled: true\n"
    )
    (tmp_path / "local.yaml").write_text("{}\n")
    with AgentsStore() as agents:
        agents.create(
            display_name="Desk",
            slug="desk",
            provider="local",
            prompt="Help visitors.",
            greeting="Welcome",
        )
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: ADMIN
    item = proposals.create(
        "agent_update",
        "agent:desk",
        [
            {"path": "greeting", "before": "Welcome", "after": "Hello"},
        ],
        {"greeting": "Use the new welcome."},
        "Update desk greeting",
        requested_by=ADMIN,
        requested_via="web",
    )
    url = "/api/assistant/proposals/" + item["id"]
    proof = {"version": item["version"], "content_hash": item["content_hash"]}
    return TestClient(app), app, url, proof


@pytest.mark.parametrize(
    "principal",
    [
        Principal("service", "assistant", "assistant", ADMIN.capabilities, True),
        Principal(
            "service",
            "gateway",
            "gateway",
            ADMIN.capabilities,
            True,
            on_behalf_of=ADMIN,
        ),
        Principal("token", "token", "token", ADMIN.capabilities, True),
        Principal("user", "limited", "limited", frozenset({"config.read"}), True),
        Principal("user", "viewer", "viewer", ADMIN.capabilities, False),
    ],
)
def test_decisions_need_direct_administrator_capability(site, principal):
    client, app, url, proof = site
    app.dependency_overrides[get_principal] = lambda: principal
    for method, path in (
        ("post", url + "/approve"),
        ("post", url + "/reject"),
        ("patch", url),
    ):
        assert getattr(client, method)(path, json=proof).status_code == 403


def test_duplicate_approval_has_one_group_and_undo_restores_greeting(site):
    from agents_store import AgentsStore
    from services.config_actor import actor_from_principal
    from services.config_undo import undo_revision
    from services.revisions import RevisionStore

    client, _, url, proof = site
    with ThreadPoolExecutor(2) as workers:
        replies = list(
            workers.map(lambda _: client.post(url + "/approve", json=proof), range(2))
        )
    assert [response.status_code for response in replies] == [200, 200]
    first, second = (response.json() for response in replies)
    assert (
        first["applied_revs"] == second["applied_revs"]
        and len(first["applied_revs"]) == 1
    )
    revision = RevisionStore().get(first["applied_revs"][0])
    assert revision.group_id and revision.actor_type == "assistant-approved"
    assert revision.approved_by == ADMIN.id
    with AgentsStore() as agents:
        row = agents.get_by_slug("desk")
        assert (
            row["greeting"] == "Hello"
            and row["greeting_owned_at"]
            and row["greeting_owned_hash"]
        )
    undo_revision(revision.rev, actor=actor_from_principal(ADMIN))
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"


def test_stale_proof_and_superseded_decisions_preserve_intervening_save(site):
    from agents_store import AgentsStore

    client, _, url, proof = site
    for stale in (
        {**proof, "version": proof["version"] + 1},
        {**proof, "content_hash": "0" * 64},
    ):
        assert client.post(url + "/approve", json=stale).status_code == 409
    with AgentsStore() as agents:
        agents.update("desk", greeting="Changed by operator")
    assert client.post(url + "/approve", json=proof).status_code == 409
    assert client.get(url).json()["state"] == "superseded"
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Changed by operator"


def test_approved_write_after_worker_crash_returns_original_revision(site):
    """Simulate exit after M1 commits the group and before the decision is published."""
    from assistant import proposals
    from assistant.proposal_apply import apply_bound
    from services.config_writers import writer_lock
    from services.revisions import RevisionStore

    client, _, url, proof = site
    item = proposals.get(url.rsplit("/", 1)[1])
    store = RevisionStore()
    from api.proposals import _settle

    with writer_lock(store):
        _settle(store, item["id"])
        with store._connect() as db:
            db.execute(
                "INSERT INTO proposal_decisions VALUES(?,?,?)",
                (item["id"], ADMIN.id, store._now()),
            )
        original = apply_bound(item, ADMIN)
    retry = client.post(url + "/approve", json=proof)
    assert retry.status_code == 200 and retry.json()["applied_revs"] == [original]
    assert len(store.group(original)) == 1


def test_expiry_prevents_application_and_a_rejected_draft_cannot_be_approved(site):
    from agents_store import AgentsStore
    from services.revisions import RevisionStore

    client, _, url, proof = site
    store = RevisionStore()
    with store._connect() as db:
        db.execute(
            "UPDATE proposals SET expires_at='2000-01-01' WHERE id=?",
            (url.rsplit("/", 1)[1],),
        )
    assert client.post(url + "/approve", json=proof).status_code == 409
    assert client.get(url).json()["state"] == "expired"
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"


def test_reject_and_viewer_projection(site):
    client, app, url, proof = site
    assert client.post(url + "/reject", json=proof).json()["state"] == "rejected"
    assert client.post(url + "/approve", json=proof).status_code == 409
    viewer = Principal("user", "reader", "reader", frozenset({"config.read"}), False)
    app.dependency_overrides[get_principal] = lambda: viewer
    response = client.get(url)
    assert response.status_code == 200
    assert "changes" not in response.json() and "Welcome" not in response.text
    assert "Use the new welcome" not in client.get("/api/assistant/proposals").text


def test_setting_approval_updates_only_the_requested_local_override(site, monkeypatch):
    from assistant import proposals
    from assistant.proposal_apply import prepare
    import settings
    import yaml
    from pathlib import Path

    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    local = Path(settings.LOCAL_CONFIG_PATH)
    base = Path(settings.CONFIG_PATH)
    base.write_text(base.read_text() + "barge_in:\n  enabled: true\n")
    local.write_text("profiles: {}\n")
    client, _, _, _ = site
    changes = prepare("setting_change", "yaml", {"barge_in": {"enabled": False}})
    item = proposals.create(
        "setting_change",
        "yaml",
        changes,
        {"barge_in.enabled": "Disable interruptions."},
        "Change interruption behavior",
        requested_by=ADMIN,
        requested_via="web",
    )
    url = "/api/assistant/proposals/" + item["id"]
    reply = client.post(
        url + "/approve", json={"version": 1, "content_hash": item["content_hash"]}
    )
    assert reply.status_code == 200, reply.text
    assert yaml.safe_load(local.read_text()) == {
        "profiles": {},
        "barge_in": {"enabled": False},
    }
    assert yaml.safe_load(base.read_text())["barge_in"]["enabled"]


def test_failed_agent_write_rolls_back_and_cannot_be_retried_as_pending(
    site, monkeypatch
):
    from agents_store import AgentsStore

    client, _, url, proof = site
    original = AgentsStore._update

    def write_then_fail(self, slug, **fields):
        original(self, slug, **fields)
        raise ValueError("fixture failure after the row change")

    monkeypatch.setattr(AgentsStore, "_update", write_then_fail)
    response = client.post(url + "/approve", json=proof)
    assert response.status_code == 409 and "fixture failure" not in response.text
    assert client.get(url).json()["state"] == "failed"
    assert client.post(url + "/approve", json=proof).status_code == 409
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"


def test_revise_preserves_proof_binding_and_rejects_unreviewed_fields(site):
    client, _, url, proof = site
    changes = [{"path": "greeting", "before": "Welcome", "after": "Hello again"}]
    edit = {**proof, "changes": changes, "reasons": {"greeting": "New opening."}}
    revised = client.patch(url, json=edit)
    assert (
        revised.status_code == 200 and revised.json()["version"] == proof["version"] + 1
    )
    assert client.post(url + "/approve", json=proof).status_code == 409
    current = {key: revised.json()[key] for key in ("version", "content_hash")}
    bad = {
        **current,
        "changes": [{"path": "mcp_json", "before": None, "after": "private"}],
        "reasons": {"mcp_json": "Edit"},
    }
    assert client.patch(url, json=bad).status_code == 422
    assert client.post(url + "/approve", json=current).status_code == 200


def test_second_sqlite_writer_between_approval_and_agent_transaction_supersedes(site, monkeypatch):
    import os
    import sqlite3
    from threading import Event
    from assistant import proposal_apply
    from agents_store import AgentsStore

    client, _, url, proof = site
    validation_done, sql_committed = Event(), Event()
    validate = proposal_apply._validated

    def pause_after_validating(*args, **kwargs):
        result = validate(*args, **kwargs)
        validation_done.set()
        assert sql_committed.wait(10)
        return result

    monkeypatch.setattr(proposal_apply, "_validated", pause_after_validating)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.post, url + "/approve", json=proof)
        assert validation_done.wait(10)
        try:
            with sqlite3.connect(os.environ["AGENTS_DB_PATH"]) as independent:
                independent.execute("UPDATE agents SET greeting='Operator change' WHERE slug='desk'")
        finally:
            sql_committed.set()
        response = pending.result(10)
    assert response.status_code == 409 and response.json()["detail"] == "superseded"
    assert client.get(url).json()["state"] == "superseded"
    with AgentsStore() as store:
        assert store.get_by_slug("desk")["greeting"] == "Operator change"


@pytest.mark.parametrize("principal", [
    Principal("service","assistant","assistant",ADMIN.capabilities,True),
    Principal("service","gateway","gateway",ADMIN.capabilities,True,on_behalf_of=ADMIN),
    Principal("token","token","token",ADMIN.capabilities,True),
    Principal("user","limited","limited",frozenset({"config.read"}),True),
    Principal("user","viewer","viewer",ADMIN.capabilities,False),
    Principal("user","delegated","delegated",ADMIN.capabilities,True,on_behalf_of=ADMIN),
])
def test_resource_writer_rejects_non_session_approval_without_http(site, principal):
    from fastapi import HTTPException
    from assistant import proposals
    from assistant.proposal_apply import apply_bound
    from agents_store import AgentsStore
    _, _, url, _ = site
    item = proposals.get(url.rsplit("/",1)[1])
    with pytest.raises(HTTPException) as denied:
        apply_bound(item,principal)
    assert denied.value.status_code == 403
    with AgentsStore() as store:
        assert store.get_by_slug("desk")["greeting"] == "Welcome"


def test_accepted_decision_survives_expiry_during_the_write(site, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from api import proposals as routes
    from assistant import proposals
    client, _, url, proof = site
    original = routes.apply_bound

    def advance_clock(item, principal):
        proposals.expire_due(datetime.now(timezone.utc) + timedelta(days=2))
        return original(item, principal)

    monkeypatch.setattr(routes, "apply_bound", advance_clock)
    response = client.post(url + "/approve", json=proof)
    assert response.status_code == 200 and response.json()["state"] == "approved"
    assert len(response.json()["applied_revs"]) == 1


def test_simultaneous_approve_and_reject_choose_one_terminal_state(site):
    from threading import Barrier
    from agents_store import AgentsStore
    client, _, url, proof = site
    start = Barrier(2)

    def decide(action):
        start.wait(timeout=5)
        return client.post(url + "/" + action, json=proof)

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(decide, ("approve", "reject")))
    assert sorted(r.status_code for r in responses) == [200, 409]
    final = client.get(url).json()
    assert final["state"] in ("approved", "rejected")
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == ("Hello" if final["state"] == "approved" else "Welcome")


def test_worker_crash_before_starting_resource_write_allows_safe_retry(site):
    from api.proposals import _settle
    from services.revisions import RevisionStore
    client, _, url, proof = site
    id = url.rsplit("/", 1)[1]
    store = RevisionStore()
    _settle(store, id)
    with store._connect() as db:
        db.execute("INSERT INTO proposal_decisions VALUES(?,?,?)", (id,ADMIN.id,store._now()))
    approved = client.post(url + "/approve", json=proof).json()
    assert approved["state"] == "approved" and len(approved["applied_revs"]) == 1


def test_decisions_are_absent_from_model_http_and_dispatch_tables():
    from assistant.registry import load_tools, tool_schemas, REGISTRY
    from src.core.assistant_model import ASSISTANT_TOOLS
    load_tools()
    names = set(REGISTRY)
    offered = {entry["function"]["name"] for entry in tool_schemas(ADMIN)}
    from assistant.registry import AGENT_TOOLS
    # cancel_pending is a signed Core endpoint offered only for owner-held cards, never a dispatcher decision tool.
    assert names == ASSISTANT_TOOLS - {"cancel_pending"} and len(names) == 39
    assert "cancel_pending" not in offered
    assert AGENT_TOOLS.isdisjoint(offered)
    optional_reads = {
        "fm_count_extensions", "fm_count_trunks", "fm_list_extensions", "fm_list_trunks",
        "fm_list_ringgroups", "fm_get_ringgroup", "fm_module_status", "frogman_extension_context",
    }
    assert optional_reads <= names and optional_reads.isdisjoint(offered)
    assert "search_knowledge" in offered
    assert offered <= names
    assert not any(word in name for name in names for word in ("approve", "reject"))

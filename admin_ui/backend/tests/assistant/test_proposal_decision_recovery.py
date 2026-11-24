"""Exercise proposal decisions with mounted authentication and independent SQLite owners."""

import json
import os
import shutil
import sqlite3
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

BACKEND = Path(__file__).resolve().parents[2]
REPO = BACKEND.parents[1]


def _paths(root, patch):
    import settings

    patch.setattr(settings, "PROJECT_ROOT", str(root))
    for key, name in {
        "CONFIG_PATH": "base.yaml",
        "LOCAL_CONFIG_PATH": "local.yaml",
        "ENV_PATH": ".env",
        "USERS_PATH": "users.json",
        "ENV_EXAMPLE_PATH": ".env.example",
    }.items():
        patch.setattr(settings, key, str(root / name))
    for key, name in {
        "AGENTS_DB_PATH": "agents.db",
        "AAVA_ADMIN_STATE_DIR": "state",
        "AAVA_MEDIA_DIR": "media",
        "CALL_HISTORY_DB_PATH": "calls.db",
    }.items():
        patch.setenv(key, str(root / name))
    import auth

    patch.setattr(auth, "USERS_PATH", settings.USERS_PATH)
    patch.setattr(auth, "FIRST_RUN_PASSWORD_PATH", str(root / "first-run"))
    patch.setattr(auth, "SECRET_KEY", os.environ["JWT_SECRET"])


def _mounted():
    from fastapi.testclient import TestClient
    from main import app

    return TestClient(app)


@pytest.fixture
def site(tmp_path, monkeypatch):
    from agents_store import AgentsStore
    from services import api_tokens
    from services.accounts import AccountStore
    from services.principal import Principal
    from retired_gateway import legacy_token
    from services.service_identities import issue_service_token

    monkeypatch.setenv("JWT_SECRET", secrets.token_hex(32))
    _paths(tmp_path, monkeypatch)
    import auth
    from assistant import proposals

    auth.save_users({})
    (tmp_path / "base.yaml").write_text(
        "default_provider: local\nproviders:\n  local:\n    enabled: true\n"
    )
    (tmp_path / "local.yaml").write_text("{}\n")
    (tmp_path / ".env").write_text("")
    with AgentsStore() as agents:
        agents.create(
            display_name="Desk",
            slug="desk",
            provider="local",
            prompt="Assist visitors.",
            greeting="Welcome",
        )
    password = secrets.token_urlsafe(24)
    store = AccountStore()
    account = store.create("fixture-operator", password, "admin")
    principal = Principal(
        "user", account.id, account.username, account.capabilities, True
    )
    client = _mounted()
    login = client.post(
        "/api/auth/login", data={"username": account.username, "password": password}
    )
    assert login.status_code == 200
    session = login.json()["access_token"]
    issued = api_tokens.issue(
        store,
        name="fixture-read",
        scopes=["config.read"],
        expires_at=None,
        actor=account.id,
        creator_id=account.id,
    )
    item = proposals.create(
        "agent_update",
        "agent:desk",
        [{"path": "greeting", "before": "Welcome", "after": "Hello"}],
        {"greeting": "Greet visitors briefly."},
        "Change greeting",
        requested_by=principal,
        requested_via="web",
    )
    yield {
        "client": client,
        "root": tmp_path,
        "session": session,
        "service": issue_service_token("assistant"),
        "api": issued["token"],
        "gateway": legacy_token(),
        "principal": principal,
        "item": item,
    }
    client.close()


def _request(client, item, action, token, *, delegated=None):
    headers = {"Authorization": "Bearer " + token}
    if delegated:
        headers["X-AVA-On-Behalf-Of"] = delegated
    return client.post(
        "/api/assistant/proposals/" + item["id"] + "/" + action,
        json={key: item[key] for key in ("version", "content_hash")},
        headers=headers,
    )


def _worker(root, label):
    from unittest.mock import patch
    from services.revisions import RevisionStore

    with pytest.MonkeyPatch.context() as isolated:
        _paths(root, isolated)
        payload = json.load(sys.stdin)
        client = _mounted()
        (root / (label + ".ready")).touch()
        deadline = time.monotonic() + 20
        while not (root / "start").exists():
            if time.monotonic() > deadline:
                raise TimeoutError("decision barrier")
            time.sleep(0.01)
        from api import proposals as routes

        def boundary(name):
            if payload["crash"] == name:
                os._exit(73)
            if payload["pause"] == name:
                (root / "paused").touch()
                _wait(root / "continue")

        def instrument(stack, owner, name, event, *, after=False, matches=None):
            original = getattr(owner, name)

            def wrapped(*args, **kwargs):
                if not after and (matches is None or matches(args, kwargs, None)):
                    boundary(event)
                result = original(*args, **kwargs)
                if after and (matches is None or matches(args, kwargs, result)):
                    boundary(event)
                return result

            stack.enter_context(patch.object(owner, name, wrapped))

        def belongs(args, kwargs, result):
            store, revisions = args[:2]
            return any(
                store.get(rev).group_id == payload["item"]["id"] for rev in revisions
            )

        with ExitStack() as stack:
            instrument(stack, routes, "_fresh", "before_intent", after=True)
            instrument(stack, routes, "apply_bound", "after_intent")
            instrument(
                stack,
                RevisionStore,
                "begin",
                "after_prepare",
                after=True,
                matches=lambda a, kw, r: kw.get("group_id") == payload["item"]["id"],
            )
            instrument(
                stack, RevisionStore, "finish_many", "after_resource", matches=belongs
            )
            instrument(
                stack,
                RevisionStore,
                "finish_many",
                "after_journal",
                after=True,
                matches=belongs,
            )
            instrument(stack, routes, "_receipt", "after_approval")
            instrument(
                stack,
                routes,
                "_item",
                "after_rejection",
                after=True,
                matches=lambda a, kw, r: r["state"] == "rejected",
            )
            response = _request(
                client, payload["item"], payload["action"], payload["session"]
            )
            result = response.json()
            (root / (label + ".json")).write_text(
                json.dumps(
                    {
                        "status": response.status_code,
                        "state": result.get("state"),
                        "revs": result.get("applied_revs", []),
                    }
                )
            )


def _wait(path):
    deadline = time.monotonic() + 15
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("decision checkpoint")
        time.sleep(0.01)


def _process_requests(
    site, actions, *, crash=None, pause=None, ready=None, paused=None
):
    children = []
    root = site["root"]
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": os.pathsep.join(map(str, (BACKEND, REPO))),
        "PYTHONDONTWRITEBYTECODE": "1",
        "JWT_SECRET": os.environ["JWT_SECRET"],
    }
    try:
        for i, action in enumerate(actions):
            label = "worker" + str(i)
            process = subprocess.Popen(
                [sys.executable, __file__, str(root), label],
                env=env,
                cwd=root,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            children.append(process)
            json.dump(
                {
                    "session": site["session"],
                    "item": site["item"],
                    "action": action,
                    "crash": crash,
                    "pause": pause,
                },
                process.stdin,
            )
            process.stdin.close()
        deadline = time.monotonic() + 25
        while not all(
            (root / f"worker{i}.ready").exists() for i in range(len(children))
        ):
            assert time.monotonic() < deadline and all(
                p.poll() is None for p in children
            ), "local decision worker did not start"
            time.sleep(0.02)
        if ready:
            ready()
        (root / "start").touch()
        if pause:
            _wait(root / "paused")
            try:
                paused()
            finally:
                (root / "continue").touch()
        with ThreadPoolExecutor(len(children)) as pool:
            codes = list(pool.map(lambda process: process.wait(30), children))
        assert codes == ([73] if crash else [0] * len(actions))
        return (
            []
            if crash
            else [
                json.loads((root / f"worker{i}.json").read_text())
                for i in range(len(children))
            ]
        )
    finally:
        for proc in children:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)


def _group(item):
    from services.revisions import RevisionStore

    with RevisionStore()._connect() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT rev,state,approved_by FROM config_revisions WHERE group_id=?",
                (item["id"],),
            )
        ]


def test_mounted_login_approves_and_issued_machine_credentials_cannot_decide(site):
    client, item = site["client"], site["item"]
    for identity in ("service", "api"):
        assert _request(client, item, "approve", site[identity]).status_code == 403
        assert not _group(item)
    assert _request(client, item, "approve", site["session"]).status_code == 200
    (row,) = _group(item)
    assert row["approved_by"] == site["principal"].id


@pytest.mark.parametrize("other", ["approve", "reject"])
def test_independent_http_workers_serialize_competing_decisions(site, other):
    from agents_store import AgentsStore
    from assistant import proposals

    a, b = _process_requests(site, ["approve", other])
    item = proposals.get(site["item"]["id"])
    rows = _group(item)
    if other == "approve":
        assert a["status"] == b["status"] == 200
        assert a["revs"] == b["revs"] == item["applied_revs"]
    else:
        assert sorted([a["status"], b["status"]]) == [200, 409]
    with AgentsStore() as agents:
        greeting = agents.get_by_slug("desk")["greeting"]
    if item["state"] == "rejected":
        assert other == "reject" and not rows and greeting == "Welcome"
    else:
        assert (
            item["state"] == "approved"
            and len(rows) == 1
            and rows[0]["state"] == "committed"
            and greeting == "Hello"
        )


def test_crash_between_agent_commit_and_journal_finalization_restores_one_receipt(site):
    from agents_store import AgentsStore

    _process_requests(site, ["approve"], crash="after_resource")
    item = site["item"]
    (row,) = _group(item)
    assert row["state"] == "pending"
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Hello"
    for _ in range(2):
        response = _request(site["client"], item, "approve", site["session"])
        assert response.status_code == 200
        assert response.json()["applied_revs"] == [row["rev"]]
    (committed,) = _group(item)
    assert (
        committed["state"] == "committed"
        and committed["approved_by"] == site["principal"].id
    )


@pytest.mark.parametrize("target", ["yaml", "agent:new_desk"])
def test_earlier_external_save_supersedes_reviewed_yaml_or_agent_creation(site, target):
    from agents_store import AgentsStore
    from assistant import proposal_apply, proposals

    if target == "yaml":
        kind = "setting_change"
        requested = {"barge_in": {"enabled": False}}
    else:
        kind = "agent_create"
        requested = {"display_name": "New Desk", "engine": "local"}
    changes = proposal_apply.prepare(kind, target, requested, validate_only=True)
    item = proposals.create(
        kind,
        target,
        changes,
        {row["path"]: "Requested by operator." for row in changes},
        "Update fixture",
        requested_by=site["principal"],
        requested_via="web",
    )
    if target == "yaml":
        (site["root"] / "local.yaml").write_text("barge_in:\n  enabled: true\n")
    else:
        with AgentsStore() as agents:
            agents.create(
                slug="new_desk",
                display_name="Operator desk",
                provider="local",
                prompt="Operator text.",
            )
    response = _request(site["client"], item, "approve", site["session"])
    assert (
        response.status_code == 409
        and proposals.get(item["id"])["state"] == "superseded"
    )
    assert not _group(item)
    if target == "yaml":
        assert (
            site["root"] / "local.yaml"
        ).read_text() == "barge_in:\n  enabled: true\n"
    else:
        with AgentsStore() as agents:
            assert agents.get_by_slug("new_desk")["prompt"] == "Operator text."


def test_retired_gateway_with_named_admin_cannot_discover_tools_or_decide(
    site,
):
    headers = {
        "Authorization": "Bearer " + site["gateway"],
        "X-AVA-On-Behalf-Of": site["principal"].id,
    }
    discover = site["client"].get("/api/assistant/tools", headers=headers)
    assert discover.status_code in (401, 403) and "tools" not in discover.json()
    for action in ("approve", "reject"):
        response = _request(
            site["client"],
            site["item"],
            action,
            site["gateway"],
            delegated=site["principal"].id,
        )
        assert response.status_code == 403
    from assistant import proposals

    assert proposals.get(site["item"]["id"])["state"] == "pending"
    assert not _group(site["item"])


@pytest.mark.parametrize(
    "action,stage,expired",
    [
        ("approve", "before_intent", True),
        ("approve", "after_intent", False),
        ("reject", "before_intent", True),
    ],
)
def test_real_expiry_worker_races_a_separate_mounted_decision(
    site, action, stage, expired
):
    from assistant import proposals
    from services.revisions import RevisionStore

    def arm():
        deadline = datetime.now(timezone.utc) + timedelta(seconds=1.5)
        with RevisionStore()._connect() as db:
            db.execute(
                "UPDATE proposals SET expires_at=? WHERE id=?",
                (deadline.isoformat(), site["item"]["id"]),
            )

    def sweep():
        with RevisionStore()._connect() as db:
            (expiry,) = db.execute(
                "SELECT expires_at FROM proposals WHERE id=?", (site["item"]["id"],)
            ).fetchone()
            (n,) = db.execute(
                "SELECT count(*) FROM proposal_decisions WHERE id=?",
                (site["item"]["id"],),
            ).fetchone()
        assert n == (0 if expired else 1)
        remaining = (
            datetime.fromisoformat(expiry) - datetime.now(timezone.utc)
        ).total_seconds()
        if remaining > 0:
            time.sleep(remaining + 0.01)
        assert proposals.expire_due() == int(expired)

    (result,) = _process_requests(site, [action], pause=stage, ready=arm, paused=sweep)
    assert result["status"] == (409 if expired else 200)
    assert proposals.get(site["item"]["id"])["state"] == (
        "expired" if expired else "approved"
    )
    assert len(_group(site["item"])) == (0 if expired else 1)


@pytest.mark.parametrize(
    "stage",
    [
        "before_intent",
        "after_intent",
        "after_prepare",
        "after_journal",
        "after_approval",
        "after_rejection",
    ],
)
def test_independent_process_death_and_repeat_decision(site, stage):
    from agents_store import AgentsStore
    from assistant import proposals

    item = site["item"]
    action = "reject" if stage == "after_rejection" else "approve"
    _process_requests(site, [action], crash=stage)
    expected = (
        "rejected"
        if action == "reject"
        else "failed"
        if stage == "after_prepare"
        else "approved"
    )
    for _ in range(2):
        response = _request(site["client"], item, action, site["session"])
        assert response.status_code == (409 if expected == "failed" else 200)
        assert proposals.get(item["id"])["state"] == expected
    rows = _group(item)
    if expected == "approved":
        assert len(rows) == 1 and rows[0]["state"] == "committed"
        assert response.json()["applied_revs"] == [rows[0]["rev"]]
    elif expected == "failed":
        assert len(rows) == 1 and rows[0]["state"] == "failed"
    else:
        assert not rows
        assert (
            _request(site["client"], item, "approve", site["session"]).status_code
            == 409
        )
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == (
            "Hello" if expected == "approved" else "Welcome"
        )


@pytest.mark.parametrize("same_installation", [False, True])
def test_restored_journal_pending_approval_requires_matching_private_installation_key(
    site, monkeypatch, same_installation
):
    from agents_store import AgentsStore
    from assistant import proposals
    from services.revisions import RevisionStore

    original = RevisionStore()
    key = original.path.with_name("revision-state.key")
    new_state = site["root"] / "restore"
    new_state.mkdir(mode=0o700)
    destination = new_state / original.path.name
    if same_installation:
        shutil.copy2(key, new_state / key.name)
    from services import accounts

    account_path = accounts.account_db_path()
    monkeypatch.setattr(accounts, "account_db_path", lambda: account_path)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(new_state))
    # An independently provisioned destination already owns its own installation key.
    if not same_installation:
        assert RevisionStore().privacy_key != original.privacy_key
    with sqlite3.connect(original.path) as src, sqlite3.connect(destination) as dst:
        src.backup(dst)
    item = site["item"]
    response = _request(site["client"], item, "approve", site["session"])
    assert response.status_code == (200 if same_installation else 409)
    restored = proposals.get(item["id"])
    assert restored["state"] == ("approved" if same_installation else "superseded")
    assert set(restored) == set(item)
    if not same_installation:
        reason = "created on another installation or before its key changed"
        assert restored["fail_reason"] == reason
        assert response.json()["detail"] == {"state": "superseded", "reason": reason}
    assert len(_group(item)) == (1 if same_installation else 0)
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == (
            "Hello" if same_installation else "Welcome"
        )


def test_mixed_recovered_rows_only_invalidate_foreign_pending_drafts(site, monkeypatch):
    from assistant import proposals
    from services.revisions import RevisionStore

    local = site["item"]
    with monkeypatch.context() as patch:
        patch.setenv("AAVA_ADMIN_STATE_DIR", str(site["root"] / "second-install"))
        foreign = proposals.create(
            "agent_update",
            local["target"],
            local["changes"],
            local["reasons"],
            local["summary"],
            requested_by=site["principal"],
            requested_via="web",
        )
        with RevisionStore()._connect() as db:
            saved = db.execute(
                "SELECT * FROM proposals WHERE id=?", (foreign["id"],)
            ).fetchone()
    with RevisionStore()._connect() as db:
        placeholders = ",".join("?" for _ in saved)
        db.execute(f"INSERT INTO proposals VALUES ({placeholders})", tuple(saved))
        db.execute(
            "INSERT INTO proposal_decisions(id,actor,decided_at) VALUES(?,?,?)",
            (foreign["id"], site["principal"].id, foreign["created_at"]),
        )
    items = {item["id"]: item for item in proposals.list()}
    assert items[local["id"]]["state"] == "pending"
    assert items[foreign["id"]]["state"] == "superseded"
    assert (
        _request(site["client"], foreign, "approve", site["session"]).status_code == 409
    )
    assert not _group(foreign)
    assert (
        _request(site["client"], local, "approve", site["session"]).status_code == 200
    )
    assert "installation_tag" not in items[local["id"]]


def test_key_recovery_supersedes_pending_and_keeps_decided_history(site):
    from assistant import proposals
    from services.revisions import RevisionStore

    item = site["item"]
    terminal = proposals.create(
        "agent_update",
        item["target"],
        item["changes"],
        item["reasons"],
        item["summary"],
        requested_by=site["principal"],
        requested_via="web",
    )
    assert (
        _request(site["client"], terminal, "reject", site["session"]).status_code == 200
    )
    history = RevisionStore()
    original_key = history.privacy_key
    history.path.with_name("revision-state.key").unlink()
    reopened = RevisionStore()
    assert reopened.privacy_key != original_key
    with reopened._connect() as db:
        assert (
            db.execute(
                "SELECT floor FROM journal_key_recovery WHERE pending=0"
            ).fetchone()[0]
            > 0
        )
    assert _request(site["client"], item, "approve", site["session"]).status_code == 409
    restored = proposals.get(item["id"])
    assert restored["state"] == "superseded"
    assert (
        restored["fail_reason"]
        == "created on another installation or before its key changed"
    )
    assert proposals.get(terminal["id"])["state"] == "rejected"
    assert not _group(item)


def test_prebinding_schema_upgrade_supersedes_only_unverifiable_pending(site):
    from assistant import proposals
    from services.revisions import RevisionStore

    pending = site["item"]
    terminal = proposals.create(
        "agent_update",
        pending["target"],
        pending["changes"],
        pending["reasons"],
        pending["summary"],
        requested_by=site["principal"],
        requested_via="web",
    )
    assert (
        _request(site["client"], terminal, "reject", site["session"]).status_code == 200
    )
    held = proposals.get(terminal["id"])
    with RevisionStore()._connect() as db:
        db.execute("ALTER TABLE proposals DROP COLUMN installation_tag")
    assert (
        _request(site["client"], pending, "approve", site["session"]).status_code == 409
    )
    assert proposals.get(pending["id"])["fail_reason"] == "created before this version"
    assert proposals.get(terminal["id"]) == held
    assert not _group(pending)


if __name__ == "__main__":
    _worker(Path(sys.argv[1]), sys.argv[2])

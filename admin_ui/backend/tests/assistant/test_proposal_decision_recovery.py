"""Exercise proposal decisions with mounted authentication and independent SQLite owners."""

import json
import os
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
        "principal": principal,
        "item": item,
    }
    client.close()


def _request(client, item, action, token):
    return client.post(
        "/api/assistant/proposals/" + item["id"] + "/" + action,
        json={key: item[key] for key in ("version", "content_hash")},
        headers={"Authorization": "Bearer " + token},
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
        finish = RevisionStore.finish_many

        def at_finish(store, revs, *args, **kwargs):
            if payload["crash"] and any(
                store.get(r).group_id == payload["item"]["id"] for r in revs
            ):
                os._exit(
                    73
                )  # the Agent transaction has committed, the journal transaction has not
            return finish(store, revs, *args, **kwargs)

        with patch.object(RevisionStore, "finish_many", at_finish):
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


def _process_requests(site, actions, *, crash=False):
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
        (root / "start").touch()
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

    _process_requests(site, ["approve"], crash=True)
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


if __name__ == "__main__":
    _worker(Path(sys.argv[1]), sys.argv[2])

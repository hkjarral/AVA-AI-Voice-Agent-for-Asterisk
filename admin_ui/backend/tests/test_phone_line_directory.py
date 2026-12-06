"""Named human directory controls use real stores and a synthetic fixed read."""

from dataclasses import replace
import time
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.principal import Principal, get_principal
from services.accounts import AccountStore
from services import account_audit


@pytest.fixture
def directory(tmp_path, monkeypatch):
    import auth
    from services import chat_phone_lines as lines
    from api import chat_phone_lines as api
    from services.route_policy import enforce
    from fastapi import Depends

    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = AccountStore()
    admin = store.create("owner", "fictional-sample-password", "admin")
    viewer = store.create(
        "reader", "fictional-sample-password", "viewer", ["config.read"]
    )
    owner = Principal("user", admin.id, admin.username, admin.capabilities, True)
    selected = [owner]
    from services import pbx_commands

    rows = [
        {
            "registration_id": "a" * 24,
            "status": "registered",
            "default_name": "Callcentric out",
        }
    ]

    async def sample(_):
        return pbx_commands.RegistrationDirectory(
            observed_at=time.time(), coverage="known", registrations=rows.copy()
        )

    monkeypatch.setattr(lines, "_sample", sample)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(api.router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: selected[0]
    with TestClient(app) as client:
        yield client, selected, owner, viewer, store, rows


def test_defaults_rename_reset_version_exact_identity_and_audit(directory):
    client, _, _, _, store, rows = directory
    view = client.get("/api/chat/phone-lines")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["coverage"] == "known" and body["version"] == 1
    assert (
        body["lines"][0]["name"] == "Callcentric out"
        and body["lines"][0]["custom_name"] is False
    )
    renamed = client.put(
        "/api/chat/phone-lines/" + "a" * 24 + "/name",
        json={"expected": 1, "name": "Main office"},
    )
    assert renamed.status_code == 200, renamed.text
    assert (
        renamed.json()["version"] == 2
        and renamed.json()["lines"][0]["name"] == "Main office"
    )
    assert (
        client.put(
            "/api/chat/phone-lines/" + "a" * 24 + "/name",
            json={"expected": 1, "name": "Wrong stale"},
        ).status_code
        == 409
    )
    rows[:] = [
        {
            "registration_id": "b" * 24,
            "status": "registered",
            "default_name": "Second carrier",
        }
    ]
    assert (
        client.put(
            "/api/chat/phone-lines/" + "a" * 24 + "/name",
            json={"expected": 2, "name": "Wrong target"},
        ).status_code
        == 409
    )
    assert (
        client.get("/api/chat/phone-lines").json()["lines"][0]["name"]
        == "Second carrier"
    )
    rows[:] = [
        {
            "registration_id": "a" * 24,
            "status": "registered",
            "default_name": "Callcentric out",
        }
    ]
    reset = client.put(
        "/api/chat/phone-lines/" + "a" * 24 + "/name",
        json={"expected": 2, "name": None},
    )
    assert (
        reset.status_code == 200
        and reset.json()["lines"][0]["name"] == "Callcentric out"
    )
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM account_audit WHERE summary='Named a phone line'"
            ).fetchone()[0]
            == 2
        )


def test_viewer_service_and_stale_authority_cannot_read_or_name(directory):
    client, selected, owner, viewer, store, _ = directory
    for p in [
        Principal("user", viewer.id, viewer.username, viewer.capabilities, False),
        replace(owner, kind="service"),
    ]:
        selected[0] = p
        assert client.get("/api/chat/phone-lines").status_code == 403
        assert (
            client.put(
                "/api/chat/phone-lines/" + "a" * 24 + "/name",
                json={"expected": 1, "name": "No"},
            ).status_code
            == 403
        )
    selected[0] = owner
    store.create("backup-admin", "fictional-sample-password", "admin")
    store.set_disabled(owner.id, True)
    assert client.get("/api/chat/phone-lines").status_code == 403


def test_unsafe_name_no_alias_or_private_echo(directory):
    client, *_ = directory
    response = client.put(
        "/api/chat/phone-lines/" + "a" * 24 + "/name",
        json={"expected": 1, "name": "password=synthetic-secret"},
    )
    assert response.status_code == 422 and "synthetic-secret" not in response.text


def test_concurrent_names_cannot_overwrite_same_version(directory):
    from concurrent.futures import ThreadPoolExecutor

    client, *_ = directory

    def save(name):
        return client.put(
            "/api/chat/phone-lines/" + "a" * 24 + "/name",
            json={"expected": 1, "name": name},
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(save, ["First name", "Second name"]))
    assert sorted(results) == [200, 409]
    assert client.get("/api/chat/phone-lines").json()["version"] == 2


def test_unavailable_or_stale_evidence_never_exposes_cached_alias_or_saves(
    directory, monkeypatch
):
    from services import chat_phone_lines as lines, pbx_commands

    client, *_ = directory
    assert (
        client.put(
            "/api/chat/phone-lines/" + "a" * 24 + "/name",
            json={"expected": 1, "name": "Main office"},
        ).status_code
        == 200
    )

    async def stale(_):
        return pbx_commands.RegistrationDirectory(
            observed_at=time.time() - 16,
            coverage="known",
            registrations=[
                {
                    "registration_id": "a" * 24,
                    "status": "registered",
                    "default_name": "Callcentric out",
                }
            ],
        )

    monkeypatch.setattr(lines, "_sample", stale)
    view = client.get("/api/chat/phone-lines").json()
    assert view["coverage"] == "unknown" and view["lines"] == []
    assert (
        client.put(
            "/api/chat/phone-lines/" + "a" * 24 + "/name",
            json={"expected": 2, "name": "No stale save"},
        ).status_code
        == 503
    )


def test_current_grants_rechecked_after_identity_read(directory, monkeypatch):
    from services import chat_phone_lines as lines, pbx_commands

    client, _, owner, _, store, rows = directory
    store.create("backup-admin", "fictional-sample-password", "admin")

    async def revoked(_):
        store.set_disabled(owner.id, True)
        return pbx_commands.RegistrationDirectory(
            observed_at=time.time(), coverage="known", registrations=rows
        )

    monkeypatch.setattr(lines, "_sample", revoked)
    response = client.get("/api/chat/phone-lines")
    assert response.status_code == 403 and "Callcentric" not in response.text

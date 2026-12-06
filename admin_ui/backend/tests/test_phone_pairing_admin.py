"""Inspect synthetic Docker summaries and the signed, same-host repair boundary."""

import hashlib
import pytest
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient

from services import phone_pairing_checks as pairing


def mount(name, path, writable):
    return {
        "Name": name,
        "Source": "/volumes/" + name + "/_data",
        "Type": "volume",
        "Destination": path,
        "RW": writable,
    }


def test_only_engine_reads_private_key_and_only_engine_writes_public_trust():
    rows = [
        {
            "Names": ["/ai_engine"],
            "Mounts": [
                mount("private", pairing.PRIVATE, True),
                mount("trust", pairing.TRUST, True),
            ],
        },
        {"Names": ["/admin_ui"], "Mounts": [mount("trust", pairing.TRUST, False)]},
    ]
    assert pairing.mount_status(rows) == "verified"
    for extra in (
        mount("private", "/other", False),
        mount("trust", "/other", True),
        {"Type": "bind", "Source": "/volumes", "Destination": "/other", "RW": False},
    ):
        assert pairing.mount_status(rows + [{"Names": ["/other"], "Mounts": [extra]}]) == "unsafe"
    rows[1]["Mounts"][0]["RW"] = True
    assert pairing.mount_status(rows) == "unsafe"


@pytest.mark.asyncio
async def test_repair_is_one_pinned_request_and_fingerprint_must_match(monkeypatch):
    observed = []
    digest = hashlib.sha256(b"x" * 32).hexdigest()

    async def control(url):
        observed.append(url)
        return {"status": "paired", "fingerprint": digest}

    monkeypatch.setattr(pairing, "control", control)
    monkeypatch.setattr(pairing, "observe_mounts", lambda: "verified")
    monkeypatch.setattr(
        pairing, "model_loopback_targets", lambda path: ["http://127.0.0.1:1" + path]
    )
    monkeypatch.setattr(pairing, "public_digest", lambda: digest)
    reply = await pairing.check(rotate=True)
    assert reply == {"status": "paired", "mounts": "verified", "topology": "same_host"}
    assert observed == ["http://127.0.0.1:1/phone-pairing/repair"]
    monkeypatch.setattr(pairing, "public_digest", lambda: "0" * 64)
    assert (await pairing.check())["status"] == "not_paired"
    for mounts in ("unsafe", "unverified"):
        monkeypatch.setattr(pairing, "observe_mounts", lambda: mounts)
        assert (await pairing.check(rotate=True))["status"] == "unavailable"
    monkeypatch.setattr(pairing, "model_loopback_targets", lambda _: [])
    assert (await pairing.check(rotate=True))["topology"] == "loopback_required"
    assert len(observed) == 2


def test_real_routes_require_session_approval_and_no_repair_parameters(monkeypatch):
    from api import phone_pairing
    from services.route_policy import enforce, SESSION_APPROVAL, policy_of

    paths = [r for r in phone_pairing.router.routes if "/phone-pairing" in r.path]
    assert len(paths) == 2 and all(policy_of(r) == SESSION_APPROVAL for r in paths)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(phone_pairing.router, prefix="/api/system")
    client = TestClient(app)
    assert client.post("/api/system/phone-pairing/repair").status_code in (401, 403)
    app.dependency_overrides[enforce] = lambda: None
    repaired = []

    async def check(*, rotate=False):
        repaired.append(rotate)
        return {"status": "paired", "mounts": "verified", "topology": "same_host"}

    monkeypatch.setattr(pairing, "check", check)
    for url, opts in [
        ("/api/system/phone-pairing/repair?x=1", {}),
        ("/api/system/phone-pairing/repair", {"json": {"key": "unused"}}),
    ]:
        assert client.post(url, **opts).status_code == 400
    assert client.get("/api/system/phone-pairing").status_code == 200
    assert client.post("/api/system/phone-pairing/repair").status_code == 200
    assert repaired == [False, True]


@pytest.mark.asyncio
async def test_signed_admin_repair_and_observe_across_real_ephemeral_loopback(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from api import system
    from services import engine_pairing
    from src.core import phone_pairing, phone_pairing_control
    from src.core.admin_request_auth import AdminRequestVerifier

    admin_private, admin_trust, engine_private, engine_trust = [
        tmp_path / name
        for name in ("admin-private", "admin-trust", "engine-private", "engine-trust")
    ]
    for directory in (admin_private, admin_trust, engine_private, engine_trust):
        directory.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(admin_private))
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", admin_trust / "admin.pub")
    monkeypatch.setattr(phone_pairing, "PRIVATE_DIR", engine_private)
    monkeypatch.setattr(phone_pairing, "PUBLIC_KEY", engine_trust / "phone.pub")
    monkeypatch.setattr(pairing, "PHONE_PUBLIC_KEY", phone_pairing.PUBLIC_KEY)
    monkeypatch.setattr(pairing, "observe_mounts", lambda: "verified")
    assert engine_pairing.ensure_pairing() == "paired"
    engine = SimpleNamespace(
        _admin_request_verifier=AdminRequestVerifier(engine_pairing.PUBLIC_KEY)
    )
    app = web.Application()
    phone_pairing_control.register(app, engine)
    async with TestServer(app, host="127.0.0.1") as server:
        monkeypatch.setattr(
            system, "_ai_engine_health_urls", lambda path: [str(server.make_url(path))]
        )
        assert (await pairing.check())["status"] == "not_paired"
        assert phone_pairing.ensure_phone_pairing() == "paired"
        before = phone_pairing.PUBLIC_KEY.read_bytes()
        assert (await pairing.check())["status"] == "paired"
        assert (await pairing.check(rotate=True))["status"] == "paired"
        assert before != phone_pairing.PUBLIC_KEY.read_bytes()
        assert (await pairing.check())["status"] == "paired"

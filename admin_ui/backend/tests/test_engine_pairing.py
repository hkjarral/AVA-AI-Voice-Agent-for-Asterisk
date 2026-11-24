"""Admin signing and persistent pairing use only synthetic private directories."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import stat
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import httpx
import pytest

from services import engine_pairing as pairing
from src.core.admin_request_auth import signature_input


@pytest.fixture
def directories(tmp_path, monkeypatch):
    private = tmp_path / "admin-state"
    public = tmp_path / "trust"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(pairing, "PUBLIC_KEY", public / "admin.pub")
    return private, public


def verify(public, path, body, headers, method="POST"):
    sig = bytes.fromhex(headers["X-AVA-Signature"])
    nonce = headers["X-AVA-Nonce"]
    ts = headers["X-AVA-Timestamp"]
    assert len(sig) == 64 and len(bytes.fromhex(nonce)) == 16
    assert abs(float(ts) - time.time()) < 30
    import hashlib
    assert headers["X-AVA-Content-SHA256"] == hashlib.sha256(body).hexdigest()
    public.verify(sig, signature_input(method, path, body, ts, nonce))


def test_first_start_reopen_and_independent_workers_share_one_private_pair(directories):
    private, public = directories
    assert pairing.pairing_status() == "not_paired"
    assert not list(private.iterdir()) and not list(public.iterdir())
    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(lambda _: pairing.ensure_pairing(), range(24))) == {
            "paired"
        }
    pub = public / "admin.pub"
    key = private / "admin-engine.key"
    assert len(pub.read_bytes()) == len(key.read_bytes()) == 32
    assert stat.S_IMODE(pub.stat().st_mode) == 0o644
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    original = pub.read_bytes()
    assert pairing.ensure_pairing() == "paired" and pub.read_bytes() == original
    assert set(p.name for p in private.iterdir()) == {"admin-engine.key"}
    assert pairing.pairing_status() == "paired"


def test_rotation_changes_authority_and_resumes_after_interrupted_publication(
    directories, monkeypatch
):
    private, public = directories
    assert pairing.ensure_pairing() == "paired"
    location = public / "admin.pub"
    prior = Ed25519PublicKey.from_public_bytes(location.read_bytes())
    url = "http://127.0.0.1:15000/assistant/complete"
    body, old = pairing.signed_json_request("POST", url, {"question": "Café"})
    verify(prior, "/assistant/complete", body, old)
    previous = os.replace

    def interrupt(src, dst, **kwargs):
        if str(dst) == "admin-engine.key":
            raise OSError("simulated interruption")
        return previous(src, dst, **kwargs)

    with monkeypatch.context() as stopped:
        stopped.setattr(pairing.os, "replace", interrupt)
        assert pairing.repair_pairing() != "paired"
    updated = location.read_bytes()
    after = Ed25519PublicKey.from_public_bytes(updated)
    with pytest.raises(InvalidSignature):
        verify(after, "/assistant/complete", body, old)
    assert pairing.ensure_pairing() == "paired" and location.read_bytes() == updated
    new_body, fresh = pairing.signed_json_request("POST", url, {"question": "Café"})
    assert new_body == body and fresh["X-AVA-Nonce"] != old["X-AVA-Nonce"]
    verify(after, "/assistant/complete", new_body, fresh)
    assert set(p.name for p in private.iterdir()) == {"admin-engine.key"}


@pytest.mark.parametrize(
    "problem",
    [
        "missing-private",
        "missing-public",
        "wrong-public",
        "linked-private",
        "linked-public",
        "public-dir-writable",
        "private-readable",
        "no-state-dir",
    ],
)
def test_changed_or_insecure_pairing_never_signs_or_silently_overwrites(
    directories, monkeypatch, problem
):
    priv, trust = directories
    assert pairing.ensure_pairing() == "paired"
    key, pub = priv / "admin-engine.key", trust / "admin.pub"
    if problem == "no-state-dir":
        monkeypatch.delenv("AAVA_ADMIN_STATE_DIR")
    elif problem == "private-readable":
        key.chmod(0o644)
    elif problem == "public-dir-writable":
        trust.chmod(0o777)
    elif problem == "missing-private":
        key.unlink()
    elif problem == "missing-public":
        pub.unlink()
        (trust / "unexpected-file").touch()
    elif problem == "wrong-public":
        pub.write_bytes(b"x" * 32)
    else:
        p = key if problem == "linked-private" else pub
        saved = p.with_suffix(".fixture")
        p.rename(saved)
        p.symlink_to(saved)
    before = pub.read_bytes() if pub.exists() else None
    assert pairing.pairing_status() != "paired" and pairing.ensure_pairing() != "paired"
    with pytest.raises(pairing.PairingUnavailable):
        pairing.signed_json_request("POST", "http://127.0.0.1/assistant/complete", {})
    assert (pub.read_bytes() if pub.exists() else None) == before


@pytest.mark.parametrize(
    "url",
    [
        "http://service.invalid/assistant/complete",
        "http://127.0.0.1@remote.invalid/assistant/complete",
        "http://remote.invalid@127.0.0.1/assistant/complete",
        "http://127.0.0.1/assistant/complete?x=1",
        "http://127.0.0.1/assistant/complete#address",
        "http://127.0.0.1/metrics",
    ],
)
def test_signing_refuses_unapproved_destinations_or_paths(directories, url):
    assert pairing.ensure_pairing() == "paired"
    with pytest.raises(pairing.PairingUnavailable):
        pairing.signed_json_request("POST", url, {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,path", [("complete", "/assistant/complete"), ("turn", "/agents/test/turn")]
)
async def test_each_http_caller_only_sends_signed_bytes_to_loopback(
    directories, monkeypatch, name, path
):
    from api import agent_test, system
    from assistant import runtime

    assert pairing.ensure_pairing() == "paired"
    key = Ed25519PublicKey.from_public_bytes(
        (directories[1] / "admin.pub").read_bytes()
    )
    requests = []

    async def respond(req):
        requests.append(req)
        verify(key, path, req.content, req.headers)
        assert "authorization" not in req.headers
        assert json.loads(req.content) == {"messages": []}
        return httpx.Response(307, headers={"Location": "https://other.invalid"})

    ctor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: ctor(transport=httpx.MockTransport(respond), **kw),
    )
    monkeypatch.setattr(
        system,
        "_get_health_api_token",
        lambda: pytest.fail("health token must not be read"),
    )
    run, error = (
        (runtime._complete, runtime.CompletionUnavailable)
        if name == "complete"
        else (agent_test.forward_turn, agent_test.TurnError)
    )
    for host in ("engine.invalid", "127.0.0.1"):
        monkeypatch.setattr(
            system,
            "_ai_engine_health_urls",
            lambda suffix: [f"http://{host}:15000" + suffix],
        )
        with pytest.raises(error):
            await run({"messages": []})
        assert len(requests) == (1 if host == "127.0.0.1" else 0)


@pytest.mark.asyncio
async def test_admin_lifespan_provisions_pair_then_survives_missing_trust(
    directories, monkeypatch
):
    import main
    from services import (
        alerts,
        admin_state_migration,
        config_writers,
        service_identities,
    )
    from migrations import m4_agent_text

    @asynccontextmanager
    async def background():
        yield

    for obj, name in (
        (main, "_upgrade_existing_agent_store"),
        (main.auth, "remember_recovery_versions"),
        (admin_state_migration, "migrate_admin_state"),
        (config_writers, "refresh_history"),
        (m4_agent_text, "run_pending"),
        (service_identities, "ensure_service_token"),
    ):
        monkeypatch.setattr(obj, name, lambda *a, **k: None)
    monkeypatch.setattr(alerts, "background", background)
    async with main._lifespan(main.app):
        assert pairing.pairing_status() == "paired"
    directories[1].rename(directories[1].with_name("offline"))
    async with main._lifespan(main.app):
        assert pairing.pairing_status() != "paired"


@pytest.mark.parametrize(
    "mounts",
    [
        "2 1 0:1 / / rw - overlay overlay rw",
        "2 1 0:1 / /var/lib/ava-engine-trust ro - ext4 /dev/example ro",
        "2 1 0:1 / /var/lib/ava-engine-trust-copy rw - ext4 /dev/example rw",
    ],
)
def test_packaged_context_needs_its_own_writable_trust_mount(
    directories, monkeypatch, tmp_path, mounts
):
    private, trust = directories
    info = tmp_path / "mountinfo"
    info.write_text(mounts.replace("/var/lib/ava-engine-trust", str(trust)))
    monkeypatch.setattr(pairing, "_packaged", lambda: True)
    monkeypatch.setattr(pairing, "_MOUNT_INFO", info)
    for fn in (pairing.pairing_status, pairing.ensure_pairing, pairing.repair_pairing):
        assert fn() != "paired"
    assert not list(private.iterdir()) and not list(trust.iterdir())
    info.write_text(f"2 1 0:1 / {trust} rw,relatime - ext4 /dev/example rw")
    assert pairing.ensure_pairing() == "paired"


@pytest.mark.asyncio
async def test_actual_loopback_http_both_callers_match_engine_verifier(
    directories, monkeypatch
):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from api import agent_test, system
    from assistant import runtime
    from src.core.admin_request_auth import AdminRequestVerifier, Refused

    assert pairing.ensure_pairing() == "paired"
    verifier = AdminRequestVerifier(directories[1] / "admin.pub")
    observed = []

    async def handle(request):
        try:
            raw = await verifier.read(request)
        except Refused as exc:
            return web.json_response({"error": exc.code}, status=exc.status)
        assert json.loads(raw) == {"messages": []}
        observed.append(request.path)
        if request.path == "/assistant/complete":
            return web.json_response({"ok": True})
        return web.json_response(
            {
                "reply": "Ready",
                "would_call": [],
                "trace": [],
                "total_ms": 0,
                "engine": {"provider": "fixture", "model": None, "mode": "native_text"},
                "notes": [],
            }
        )

    app = web.Application()
    app.router.add_post("/assistant/complete", handle)
    app.router.add_post("/agents/test/turn", handle)
    async with TestServer(app, host="127.0.0.1") as server:
        monkeypatch.setattr(
            system, "_ai_engine_health_urls", lambda path: [str(server.make_url(path))]
        )
        assert await runtime._complete({"messages": []}) == {"ok": True}
        assert (await agent_test.forward_turn({"messages": []}))["reply"] == "Ready"
    assert observed == ["/assistant/complete", "/agents/test/turn"]


def test_operator_can_repair_an_incomplete_or_damaged_staged_pair(directories):
    state, trust = directories
    assert pairing.ensure_pairing() == "paired"
    old = (trust / "admin.pub").read_bytes()
    broken = state / "admin-engine.next"
    broken.write_bytes(b"interrupted")
    broken.chmod(0o600)
    assert (
        pairing.ensure_pairing() != "paired"
        and (trust / "admin.pub").read_bytes() == old
    )
    assert pairing.repair_pairing() == "paired"
    assert (
        pairing.pairing_status() == "paired"
        and (trust / "admin.pub").read_bytes() != old
    )
    assert not broken.exists()


def test_separate_admin_processes_converge_on_one_pair(directories):
    import subprocess
    import sys

    state, trust = directories
    script = """
import hashlib, sys
from pathlib import Path
from services import engine_pairing as p
p.PUBLIC_KEY=Path(sys.argv[1])
assert p.ensure_pairing()=='paired'
print(hashlib.sha256(p.PUBLIC_KEY.read_bytes()).hexdigest())
"""
    backend = Path(__file__).resolve().parents[1]
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": os.pathsep.join(map(str, (backend, backend.parents[1]))),
        "AAVA_ADMIN_STATE_DIR": str(state),
    }

    def run(_):
        child = subprocess.run(
            [sys.executable, "-c", script, str(trust / "admin.pub")],
            cwd=state,
            env=env,
            capture_output=True,
            timeout=10,
        )
        assert child.returncode == 0
        return child.stdout

    with ThreadPoolExecutor(4) as pool:
        assert len(set(pool.map(run, range(4)))) == 1

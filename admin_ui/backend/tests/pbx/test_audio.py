import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services.principal import Principal, get_principal
from services.route_policy import enforce

SLUG = "desk"
RUN = "a" * 32


@pytest.fixture
def site(tmp_path, monkeypatch):
    from api import pbx_audio
    from services import pbx_audio as audio

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    binding = {
        "id": "agent-one",
        "target": "local-origin",
        "transport": "audiosocket",
        "app": "ava-app",
    }
    monkeypatch.setattr(
        audio, "_binding", lambda agent: binding.copy() if agent == SLUG else None
    )

    def operations():
        return {
            "from-ai-agent-desk": [
                "'s' => 1. NoOp(AVA agent desk) [extensions_custom.conf]",
                "2. Set(AI_AGENT=desk) [extensions_custom.conf]",
                "3. Stasis(ava-app) [extensions_custom.conf]",
                "4. Hangup() [extensions_custom.conf]",
            ],
            "ava-selftest": [
                "'s' => 1. Answer() [extensions_custom.conf]",
                "2. Echo() [extensions_custom.conf]",
                "3. Hangup() [extensions_custom.conf]",
            ],
        }

    state = {"ops": operations(), "channels": 0, "connected": True}

    async def helper(d, req):
        if req["op"] == "detect":
            return {"config_dir": "/synthetic", "channels": state["channels"]}
        assert req["op"] == "read_state" and set(req["contexts"]) == set(operations())
        return {"contexts": state["ops"], "read_only": None, "user_listed": False}

    runtime = SimpleNamespace(
        detect=AsyncMock(
            return_value=SimpleNamespace(
                mode="automatic",
                connection_status="connected",
                config_dir="/synthetic",
                socket="/run/fixture",
                targets=[
                    SimpleNamespace(target="dialplan", path="extensions_custom.conf")
                ],
                socket_uid=1000,
                socket_gid=1000,
            )
        ),
        helper=helper,
        engine_idle=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(audio, "Runtime", lambda: runtime)
    engine = AsyncMock(return_value={"test_run_id": RUN})
    monkeypatch.setattr(audio, "_engine_request", engine)
    principal = Principal(
        "user",
        "operator-id",
        "fixture-operator",
        frozenset({"config.read", "config.approve"}),
        True,
    )
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(pbx_audio.router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: principal
    with TestClient(app, base_url="http://testserver/api/pbx/") as client:
        yield client, app, state, binding, runtime, engine


def report(run=RUN, finished=True, cleanup="pass"):
    return {
        "test_run_id": run,
        "route_reached": {
            "status": "pass",
            "detail": "The local channel reached the requested agent in Stasis.",
        },
        "test_audio_exchanged": {
            "status": "fail",
            "detail": "The ordered marker was absent from the returned audio.",
        },
        "cleanup": {
            "status": cleanup,
            "detail": (
                "Diagnostic resources were released."
                if cleanup == "pass"
                else "Asterisk could not confirm complete cleanup."
            ),
        },
        "finished": finished,
    }


def test_start_and_poll_only_matching_finished_run_unlocks_another_test(site):
    client, _, _, _, _, engine = site
    assert client.post("selftest", json={"agent": SLUG}).status_code == 202
    assert engine.await_count == 1
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    other = "b" * 32
    engine.return_value = report(other)
    assert client.get("selftest/" + other).status_code == 200
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    engine.return_value = report(finished=False)
    assert client.get("selftest/" + RUN).json()["finished"] is False
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    engine.return_value = report()
    assert client.get("selftest/" + RUN).json() == report()
    assert client.get("audio-confirmation", params={"agent": SLUG}).json() == {
        "confirmation": None
    }
    engine.return_value = {"test_run_id": RUN}
    assert client.post("selftest", json={"agent": SLUG}).status_code == 202


@pytest.mark.parametrize(
    "refusal",
    [
        "agent",
        "route",
        "echo",
        "source",
        "channels",
        "engine",
        "unverified",
        "open",
        "forged",
    ],
)
def test_refusals_never_reach_engine(site, refusal, monkeypatch):
    from services import pbx_journal

    client, _, state, _, runtime, engine = site
    payload = {"agent": SLUG}
    if refusal == "agent":
        payload["agent"] = "missing"
    if refusal == "route":
        state["ops"]["from-ai-agent-desk"][
            1
        ] = "2. Set(AI_AGENT=other) [extensions_custom.conf]"
    if refusal == "source":
        state["ops"]["ava-selftest"][1] = "2. Echo() [foreign.conf]"
    if refusal == "echo":
        state["ops"]["ava-selftest"].append("4. Playback(foo) [extensions_custom.conf]")
    if refusal == "channels":
        state["channels"] = 1
    if refusal == "engine":
        runtime.engine_idle.return_value = False
    if refusal == "unverified":
        runtime.detect.return_value.mode = "guided_remote"
    if refusal == "open":
        monkeypatch.setattr(pbx_journal, "open_run", lambda: {"state": "writing"})
    if refusal == "forged":
        payload["context"] = "another-context"
    assert client.post("selftest", json=payload).status_code in (404, 409, 422, 503)
    engine.assert_not_awaited()


def test_confirmation_is_session_only_and_tied_to_immutable_agent_and_target(site):
    client, app, _, binding, _, engine = site
    assert (
        client.post("confirm-audio", json={"agent": SLUG, "consent": 1}).status_code
        == 422
    )
    assert (
        client.post("confirm-audio", json={"agent": SLUG, "consent": False}).status_code
        == 422
    )
    data = client.post("confirm-audio", json={"agent": SLUG, "consent": True}).json()[
        "confirmation"
    ]
    assert data["confirmed_by"] == "fixture-operator" and data["confirmed_at"]
    for key in ("id", "target", "transport", "app"):
        old = binding[key]
        binding[key] = "changed"
        assert client.get("audio-confirmation", params={"agent": SLUG}).json() == {
            "confirmation": None
        }
        binding[key] = old
    app.dependency_overrides[get_principal] = lambda: Principal(
        "user", "reader", "Reader", frozenset({"config.read"}), False
    )
    assert client.get("audio-confirmation", params={"agent": SLUG}).json() == {
        "confirmation": data
    }
    for route, body in (
        ("selftest", {"agent": SLUG}),
        ("confirm-audio", {"agent": SLUG, "consent": True}),
    ):
        assert client.post(route, json=body).status_code == 403
    engine.assert_not_awaited()


def test_ambiguous_dispatch_reserves_across_reopen_until_expired_and_idle(
    site, monkeypatch
):
    from services import pbx_audio as audio, pbx_setup

    client, _, state, _, runtime, engine = site
    now = [1000.0]
    monkeypatch.setattr(audio, "_now", lambda: now[0])
    engine.side_effect = audio.Unavailable()
    assert client.post("selftest", json={"agent": SLUG}).status_code == 503
    engine.side_effect = None
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    with pytest.raises(pbx_setup.Refused):
        asyncio.run(pbx_setup._idle(runtime, runtime.detect.return_value))
    now[0] += audio.RESERVATION_SECONDS + 1
    state["channels"] = 1
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    state["channels"] = 0
    assert client.post("selftest", json={"agent": SLUG}).status_code == 202
    assert engine.await_count == 2


def test_malformed_engine_evidence_is_refused_without_disclosing_detail(site):
    client, _, _, _, _, engine = site
    for result in (
        report("b" * 32),
        {**report(), "finished": "true"},
        {
            **report(),
            "route_reached": {
                "status": "pass",
                "detail": "Synthetic private explanation.",
            },
        },
    ):
        engine.return_value = result
        reply = client.get("selftest/" + RUN)
        assert reply.status_code == 503 and "Synthetic private" not in reply.text


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "lost", "redirect", "oversize"])
async def test_real_signer_fixed_loopback_body_and_no_second_originate(
    tmp_path, monkeypatch, outcome
):
    import httpx
    import json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from services import engine_pairing, pbx_audio
    from src.core.admin_request_auth import signature_input

    state, trust = tmp_path / "private", tmp_path / "trust"
    state.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert engine_pairing.ensure_pairing() == "paired"
    public = Ed25519PublicKey.from_public_bytes((trust / "admin.pub").read_bytes())
    seen = []

    def send(request):
        hdr = request.headers
        public.verify(
            bytes.fromhex(hdr["X-AVA-Signature"]),
            signature_input(
                request.method,
                request.url.path,
                request.content,
                hdr["X-AVA-Timestamp"],
                hdr["X-AVA-Nonce"],
            ),
        )
        seen.append((request.method, str(request.url)))
        if outcome == "lost":
            raise httpx.ReadTimeout("response lost", request=request)
        if outcome == "redirect":
            return httpx.Response(
                307, headers={"Location": "http://example.invalid/elsewhere"}
            )
        if outcome == "oversize":
            return httpx.Response(202, stream=httpx.ByteStream(b"x" * 2049))
        payload = {"test_run_id": RUN} if request.method == "POST" else report()
        assert request.content == (
            b'{"agent":"desk"}' if request.method == "POST" else b""
        )
        return httpx.Response(
            202 if request.method == "POST" else 200,
            stream=httpx.ByteStream(json.dumps(payload).encode()),
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **opts: real(transport=httpx.MockTransport(send), **opts),
    )
    monkeypatch.setattr(
        pbx_audio,
        "model_loopback_targets",
        lambda path: ["http://127.0.0.1:15000" + path, "http://127.0.0.1:15001" + path],
    )
    if outcome == "ok":
        assert await pbx_audio._engine_request(
            "POST", "/pbx/selftest", {"agent": "desk"}
        ) == {"test_run_id": RUN}
        assert (await pbx_audio.report(RUN, release=False)).finished
        assert len(seen) == 2 and seen[-1][0] == "GET"
    else:
        with pytest.raises(pbx_audio.Unavailable):
            await pbx_audio._engine_request("POST", "/pbx/selftest", {"agent": "desk"})
        assert len(seen) == 1


def test_stale_dispatcher_cannot_associate_old_id_after_new_reservation(
    site, monkeypatch
):
    from services import pbx_audio as audio

    now = [1000.0]
    monkeypatch.setattr(audio, "_now", lambda: now[0])
    first = audio._reserve()
    now[0] += audio.RESERVATION_SECONDS + 1
    second = audio._reserve()
    audio._set_id("b" * 32, second)
    audio._set_id(RUN, first)
    assert audio._reservation()[1] == "b" * 32


def test_reading_empty_confirmation_does_not_create_operator_state(site):
    from services import alerts

    client, *_ = site
    assert not alerts._path().exists()
    assert client.get("audio-confirmation", params={"agent": SLUG}).json() == {
        "confirmation": None
    }
    assert not alerts._path().exists()


def test_parallel_admission_and_unknown_cleanup_require_both_fresh_idle_facts(
    site, monkeypatch
):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from services import pbx_audio as audio

    client, _, state, _, runtime, engine = site
    entered = threading.Event()
    released = threading.Event()

    async def delayed(*_):
        entered.set()
        await asyncio.to_thread(released.wait, 3)
        return {"test_run_id": RUN}

    engine.side_effect = delayed
    now = [1000.0]
    monkeypatch.setattr(audio, "_now", lambda: now[0])
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, "selftest", json={"agent": SLUG})
        try:
            assert entered.wait(2)
            assert client.post("selftest", json={"agent": SLUG}).status_code == 409
        finally:
            released.set()
        assert first.result().status_code == 202
    assert engine.await_count == 1
    engine.side_effect = None
    engine.return_value = report(cleanup="unknown")
    assert client.get("selftest/" + RUN).status_code == 200
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    now[0] += audio.RESERVATION_SECONDS + 1
    engine.return_value = report(finished=False)
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    engine.return_value = report(cleanup="unknown")
    state["channels"] = 1
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    state["channels"] = 0
    runtime.engine_idle.return_value = False
    assert client.post("selftest", json={"agent": SLUG}).status_code == 409
    runtime.engine_idle.return_value = True
    engine.side_effect = lambda method, *_: (
        report(cleanup="unknown") if method == "GET" else {"test_run_id": "c" * 32}
    )
    assert client.post("selftest", json={"agent": SLUG}).status_code == 202


def test_same_slug_replacement_and_media_changes_using_real_agent_database(
    tmp_path, monkeypatch
):
    from api import config, system
    from agents_store import AgentsStore
    from services import pbx_audio as audio
    from services.principal import Principal

    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    ari = {"scheme": "http", "host": "pbx.invalid", "port": 8088}
    settings = {
        "audio_transport": "audiosocket",
        "asterisk": {"app_name": "fixture-app"},
    }
    monkeypatch.setattr(system, "_ari_env_settings", lambda: dict(ari))
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: dict(settings))
    who = Principal(
        "user", "fixed-operator-id", "operator", frozenset({"config.approve"}), True
    )
    with AgentsStore() as db:
        db.create(
            display_name="Desk", slug="desk", provider="local", greeting="", prompt=""
        )
        assert (
            audio.confirmation("desk", actor=who)["confirmation"]["confirmed_by"]
            == "operator"
        )
        ari["host"] = "different.invalid"
        assert audio.confirmation("desk") == {"confirmation": None}
        ari["host"] = "pbx.invalid"
        settings["audio_transport"] = "externalmedia"
        assert audio.confirmation("desk") == {"confirmation": None}
        settings["audio_transport"] = "audiosocket"
        db.delete("desk")
        db.create(
            display_name="Desk", slug="desk", provider="local", greeting="", prompt=""
        )
        assert audio.confirmation("desk") == {"confirmation": None}


def test_reopened_process_refuses_unknown_unexpired_dispatch(site):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from services import pbx_audio as audio

    audio._reserve()
    backend = Path(__file__).resolve().parents[2]
    command = """
import asyncio
from services import pbx_audio as audio
try: asyncio.run(audio.require_available())
except audio.Busy: raise SystemExit(0)
raise SystemExit(1)
"""
    read = subprocess.run(
        [sys.executable, "-c", command],
        cwd=backend,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, sys.path))},
        capture_output=True,
        timeout=8,
    )
    assert read.returncode == 0, read.stderr.decode()[-400:]


def test_finished_route_evidence_keeps_binding_and_never_uses_another_run(site):
    from services import pbx_audio as audio

    client, _, _, binding, _, engine = site
    assert client.post("selftest", json={"agent": SLUG}).status_code == 202
    for raw in (report("b" * 32), report(finished=False)):
        engine.return_value = raw
        assert client.get("selftest/" + raw["test_run_id"]).status_code == 200
        assert audio.latest_test_facts() == {}
    engine.return_value = report()
    assert client.get("selftest/" + RUN).status_code == 200
    assert audio.latest_test_facts() == {"test_call": True, "audiosocket_from_asterisk": False}
    binding["id"] = "replacement"
    assert audio.latest_test_facts() == {}


@pytest.mark.parametrize("actor", [
    None,
    Principal("user", "viewer", "fixture", frozenset({"config.read"}), False),
    Principal("service", "worker", "fixture", frozenset({"config.read"}), True),
    Principal("user", "admin", "fixture", frozenset({"config.read"}), True, on_behalf_of="delegated"),
])
def test_audio_writes_check_own_admin_even_without_global_policy(site, monkeypatch, actor):
    from api import pbx_audio
    from services import pbx_audio as audio
    from unittest.mock import Mock

    app = FastAPI()
    app.include_router(pbx_audio.router)
    app.dependency_overrides[get_principal] = lambda: actor
    start, confirm = AsyncMock(), Mock()
    monkeypatch.setattr(audio, "start", start)
    monkeypatch.setattr(audio, "confirmation", confirm)
    with TestClient(app) as client:
        assert client.post("/selftest", json={"agent": SLUG}).status_code == 403
        assert client.post("/confirm-audio", json={"agent": SLUG, "consent": True}).status_code == 403
    start.assert_not_awaited()
    confirm.assert_not_called()


@pytest.mark.asyncio
async def test_accepted_run_records_result_when_browser_closes_and_watcher_restarts(site, monkeypatch):
    from services import pbx_audio as audio

    _, _, _, _, _, engine = site
    await audio.start(SLUG)
    await audio.stop_observing_tests()
    assert audio.latest_test_facts() == {}
    engine.return_value = report()
    monkeypatch.setattr(audio, "_POLL_SECONDS", .01)
    await audio.resume_observing_test()
    for _ in range(50):
        if audio.latest_test_facts():
            break
        await asyncio.sleep(.01)
    assert audio.latest_test_facts()["test_call"] is True
    await audio.stop_observing_tests()


@pytest.mark.asyncio
async def test_healthy_producers_complete_every_pbx_checklist_item(site, setup_runtime, monkeypatch):
    from services import checklist, connection_check as checks, pbx_audio as audio, pbx_setup, pbx_detect
    from api import live_status

    actor = Principal("user", "operator", "fixture", frozenset({"config.read"}), True)
    monkeypatch.setattr(pbx_detect, "DEFAULT_SOCKET", "/fixture/asterisk.ctl")
    monkeypatch.setattr(pbx_detect, "_target_digest", lambda: b"fixture")
    monkeypatch.setattr(pbx_detect, "_detect", lambda overrides: setup_runtime.detect())
    monkeypatch.setattr(pbx_setup, "_runtime", lambda given: given or setup_runtime)
    preview = await pbx_setup.preview(actor, runtime=setup_runtime)
    assert (await pbx_setup.apply(preview.plan_id, actor, consent=True, runtime=setup_runtime)).outcome == "applied"
    await pbx_detect.detect()
    _, _, _, _, _, engine = site
    await audio.start(SLUG)
    raw = report()
    raw["test_audio_exchanged"] = {"status":"pass","detail":"The engine received the ordered marker back on the selected transport."}
    engine.return_value = raw
    await audio.report(RUN)
    await audio.stop_observing_tests()

    monkeypatch.setattr(checks, "_host", AsyncMock(return_value={"docker_socket_group": True,
        "media_permissions":True, "selinux":"permissive", "bind_admin":"loopback"}))
    monkeypatch.setattr(checks, "_ari", AsyncMock(return_value={"ari_reachable":True,"ari_login":True,"app_registered":True}))
    shared_history = {"state": "ready", "kernel": "a" * 64, "file": "b" * 64}
    monkeypatch.setattr(checks, "_call_history", AsyncMock(return_value=shared_history))
    monkeypatch.setattr(checks, "_engine", AsyncMock(return_value={"transport":"audiosocket", "asterisk_connected":True, "call_history_store":shared_history,
        "audiosocket_listening":True,"bind_health":"loopback","bind_audiosocket":"loopback"}))
    monkeypatch.setattr(checks, "_local_listener", AsyncMock(return_value={"bind_local_ai":"loopback"}))
    rows = {row.id:row.status for row in await checks.run_checks()}
    assert set(rows.values()) == {"pass","not_applicable"}, rows
    monkeypatch.setattr(live_status, "get_live_status", AsyncMock(return_value={}))
    monkeypatch.setattr(checklist, "_agents", lambda: True)
    monkeypatch.setattr(checklist, "_dismissed", lambda: (False, False))
    monkeypatch.setattr(checklist, "_setup_progress", lambda local: (True, True))
    first = await checklist.read()
    assert next(item for item in first["items"] if item["id"]=="dialplan")["state"] == "unknown"
    for _ in range(50):
        items = (await checklist.read())["items"]
        if all(i["state"]=="done" for i in items if i["id"]!="chat"):
            break
        await asyncio.sleep(.01)
    assert all(i["state"]=="done" for i in items if i["id"]!="chat")
    await checks.stop_cached_checks()

"""Synthetic recipient-bound live wait details; no outbound services."""

from dataclasses import replace
from unittest.mock import AsyncMock
import json
import pytest
from services import chat_wait_details as detail
from services import call_feed_actions, chat_authority, chat_links
from .test_call_feed_settings import link, site


@pytest.mark.asyncio
async def test_no_identity_or_transport_before_current_grant_and_disclosure(
    site, monkeypatch
):
    _, admin, _ = site
    actor = link(admin, "telegram", "operator")
    monkeypatch.setattr(detail, "_source_subject", lambda *a: pytest.fail("no source"))
    monkeypatch.setattr(call_feed_actions, "_disclosed", lambda _: False)
    assert await detail.private_text(actor, {}) is None
    for who in (
        replace(actor, capabilities=actor.capabilities - {"calls.content"}),
        replace(actor, audience="counts"),
    ):
        assert await detail.private_text(who, {}) is None


@pytest.mark.asyncio
async def test_ephemeral_projection_sanitized_and_current_rechecked(site, monkeypatch):
    _, admin, _ = site
    actor = link(admin, "telegram", "operator")
    monkeypatch.setattr(call_feed_actions, "_disclosed", lambda _: True)
    monkeypatch.setattr(
        detail, "_source_subject", lambda *a: ("wait:" + "a" * 64, b"x" * 32)
    )
    monkeypatch.setattr(
        detail, "_engine_subject", AsyncMock(return_value="wait:" + "b" * 64)
    )
    monkeypatch.setattr(
        detail,
        "_private_read",
        AsyncMock(
            return_value={
                "schema_version": 1,
                "ownership": "d" * 64,
                "observed_at": detail._clock(),
                "state": "known",
                "reason": "ringing",
                "wait_seconds": 65.0,
                "caller": {"name": "Synthetic Caller", "number": "15555550123"},
            }
        ),
    )
    text = await detail.private_text(actor, {})
    assert "Synthetic Caller" in text and "15555550123" in text and "65 seconds" in text
    assert "wait:" not in text
    monkeypatch.setattr(chat_authority, "current", lambda _: False)
    assert await detail.private_text(actor, {}) is None


@pytest.mark.asyncio
async def test_invalid_stale_or_extra_response_never_discloses(site, monkeypatch):
    _, admin, _ = site
    actor = link(admin, "telegram", "operator")
    monkeypatch.setattr(call_feed_actions, "_disclosed", lambda _: True)
    monkeypatch.setattr(
        detail, "_source_subject", lambda *a: ("wait:" + "a" * 64, b"x" * 32)
    )
    monkeypatch.setattr(
        detail, "_engine_subject", AsyncMock(return_value="wait:" + "b" * 64)
    )
    for stamp, extra in (
        (detail._clock() - 16, {}),
        (detail._clock(), {"channel_id": "private-channel"}),
    ):
        raw = {
            "schema_version": 1,
            "ownership": "d" * 64,
            "observed_at": stamp,
            "state": "known",
            "reason": "ringing",
            "wait_seconds": 65.0,
            "caller": {"name": "Synthetic Caller", "number": "15555550123"},
            **extra,
        }
        monkeypatch.setattr(detail, "_private_read", AsyncMock(return_value=raw))
        assert await detail.private_text(actor, {}) is None


def wait_episode(stamp, engine_subject=None):
    from services import alerts, chat_alert_evaluator, chat_alert_sources

    with alerts._db() as db:
        chat_alert_evaluator._tables(db)
        key = db.execute(
            "SELECT value FROM chat_alert_meta WHERE name='private_key'"
        ).fetchone()[0]
        subject = chat_alert_sources.reference(
            key, "wait", engine_subject or "wait:" + "b" * 64
        )
        alerts._episode(db, "caller_waiting", subject, True, stamp)
        identifier = db.execute(
            "SELECT id FROM alerts WHERE subject=?", (subject,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,'opened',?)",
            (identifier, stamp),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("disclosed", [False, True])
async def test_native_attempt_private_only_after_existing_disclosure_and_no_persistence(
    site, monkeypatch, disclosed
):
    from services import chat_call_feed, chat_subscriptions, chat_operator_notices
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "operator")
    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(detail, "_clock", lambda: stamp + 5)
    wait_episode(stamp)
    chat_operator_notices.stage(stamp + 5)
    if disclosed:
        with store.transaction() as db:
            db.execute(
                "INSERT INTO call_feed_disclosures VALUES(?,?)",
                (actor.link_id, call_feed_actions._scope(actor)),
            )
    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])

    async def projection(*a):
        return detail.PrivateText(
            "Caller ID: Synthetic Caller · 15555550123. Transfer ringing for 65 seconds.",
            stamp + 5,
        )

    monkeypatch.setattr(detail, "private_text", projection)
    attempt = await exchange(
        "attempt", receipt=claim["receipt"], operator_buttons=["wait_details"]
    )
    text = json.dumps(attempt)
    assert ("15555550123" in text) is disclosed
    assert ("Synthetic Caller" in text) is disclosed
    assert attempt["card"]["buttons"][0]["action"] == "wait_details"
    assert not any(
        secret in json.dumps(attempt["card"]["buttons"])
        for secret in ("Synthetic Caller", "15555550123", "wait:")
    )
    with store.transaction() as db:
        dump = "\n".join(db.iterdump())
        assert "15555550123" not in dump and "Synthetic Caller" not in dump


@pytest.mark.asyncio
async def test_view_button_token_is_link_scope_and_active_cursor_bound(
    site, monkeypatch
):
    from services import chat_call_feed, chat_operator_notices, chat_subscriptions
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "operator")
    other = link(admin, "telegram", "second")
    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(detail, "_clock", lambda: stamp + 5)
    wait_episode(stamp)
    chat_operator_notices.stage(stamp + 5)
    listing = await exchange("list")
    for item in listing["items"]:
        claim = await exchange("claim", handle=item["handle"])
        attempt = await exchange(
            "attempt", receipt=claim["receipt"], operator_buttons=["wait_details"]
        )
        if attempt["destination"] == "operator":
            token = attempt["card"]["buttons"][0]["item_id"]
    assert detail._current_proof(actor, token) is not None
    assert detail._current_proof(other, token) is None
    reply = await detail.dispatch(actor, "/waitdetails " + token)
    assert reply.protection == "notice" and "15555550123" not in json.dumps(reply.body)
    store.create("backup-admin", "synthetic-password", "admin", ())
    store.update(admin.id, role="viewer")
    assert detail._current_proof(actor, token) is None


from .test_apply import signed


def test_real_signed_private_response_delivery_guard_and_no_model_memory(
    site, signed, monkeypatch
):
    from .test_call_feed_actions import stage, payload

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    monkeypatch.setattr(detail, "_current_proof", lambda *a: {})
    monkeypatch.setattr(call_feed_actions, "_disclosed", lambda _: True)
    monkeypatch.setattr(
        detail,
        "private_text",
        AsyncMock(
            # Each delivery recheck observes the caller again.
            side_effect=lambda *_: detail.PrivateText(
                "Caller ID: Synthetic Caller · 15555550123. Ringing for 65 seconds.",
                detail._clock(),
                "b" * 64,
            )
        ),
    )
    response = stage(signed, "/waitdetails " + "a" * 32).json()
    assert "15555550123" in response["text"] and response["receipt"]
    with store.transaction() as db:
        dump = "\n".join(db.iterdump())
        assert "15555550123" not in dump and "Synthetic Caller" not in dump
    check = {k: v for k, v in payload("").items() if k not in {"text", "want_receipt"}}
    check.update(kind="check_delivery", receipt=response["receipt"])
    assert signed("/internal/chat/message", check).json()["accepted"] is True
    delivery = {**check, "kind": "delivered"}
    assert signed("/internal/chat/message", delivery).json()["accepted"] is True
    with store.transaction() as db:
        dump = "\n".join(db.iterdump())
        assert "15555550123" not in dump and "Synthetic Caller" not in dump
    response = stage(signed, "/waitdetails " + "a" * 32).json()
    check["receipt"] = response["receipt"]
    store.create("backup-admin", "synthetic-password", "admin", ())
    store.update(admin.id, role="viewer")
    assert signed("/internal/chat/message", check).json()["accepted"] is False


@pytest.mark.asyncio
async def test_closed_whatsapp_template_does_not_read_or_include_identity(
    site, monkeypatch
):
    from services import chat_call_feed, chat_subscriptions, chat_operator_notices
    from .installations import source

    store, admin, _ = site
    actor = link(admin, "whatsapp", "operator")
    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'",
            (
                json.dumps(
                    {
                        "mode": "WHATSAPP-BUSINESS",
                        "template_layout": "report_notice_no_parameters",
                        "template_name": "synthetic_notice",
                        "template_language": "en_US",
                    }
                ),
            ),
        )
    wait_episode(stamp)
    chat_operator_notices.stage(stamp + 5)
    monkeypatch.setattr(
        detail,
        "private_text",
        lambda *a: pytest.fail("no identity projection in closed window"),
    )

    async def exchange(op, **fields):
        return await chat_subscriptions.exchange(
            {"channel": "whatsapp", **source("whatsapp"), "op": op, **fields}
        )

    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    attempt = await exchange(
        "attempt", receipt=claim["receipt"], operator_buttons=["wait_details"]
    )
    assert (
        attempt["mode"] == "template"
        and "text" not in attempt
        and "card" not in attempt
    )


@pytest.mark.asyncio
async def test_exact_engine_subject_correlation_no_queue_or_unknown_fallback(
    monkeypatch,
):
    from types import SimpleNamespace as Obj
    from services.chat_alert_sources import reference

    key = b"x" * 32
    subject = "wait:" + "b" * 64
    sample = Obj(
        coverage=Obj(state="known"),
        observed_at=detail._clock(),
        waiters=[Obj(subject=subject, state="known", reason="ringing")],
        queues=[Obj(channel_id="private-channel")],
    )
    monkeypatch.setattr(
        detail, "PBXStateClient", lambda: Obj(read=AsyncMock(return_value=sample))
    )
    assert await detail._engine_subject(reference(key, "wait", subject), key) == subject
    assert (
        await detail._engine_subject(reference(key, "wait", "private-channel"), key)
        is None
    )
    sample.coverage.state = "unknown"
    assert await detail._engine_subject(reference(key, "wait", subject), key) is None


@pytest.mark.asyncio
async def test_real_fixed_loopback_signer_private_post_and_bounded_response(
    tmp_path, monkeypatch
):
    import httpx
    from services import engine_pairing as pairing
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from src.core.admin_request_auth import signature_input

    private = tmp_path / "private"
    trust = tmp_path / "trust"
    private.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert pairing.ensure_pairing() == "paired"
    key = Ed25519PublicKey.from_public_bytes((trust / "admin.pub").read_bytes())
    real = httpx.AsyncClient
    calls = []
    body = {"ok": "synthetic"}

    async def handler(request):
        calls.append(request)
        assert (
            request.method == "POST"
            and str(request.url) == "http://127.0.0.1:15000/pbx/wait-details"
        )
        assert json.loads(request.content) == {"subject": "wait:" + "b" * 64}
        key.verify(
            bytes.fromhex(request.headers["X-AVA-Signature"]),
            signature_input(
                "POST",
                detail.PATH,
                request.content,
                request.headers["X-AVA-Timestamp"],
                request.headers["X-AVA-Nonce"],
            ),
        )
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(body).encode()))

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return real(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(
        detail, "model_loopback_targets", lambda path: ["http://127.0.0.1:15000" + path]
    )
    monkeypatch.setattr(detail.httpx, "AsyncClient", client)
    assert await detail._private_read("wait:" + "b" * 64) == body
    body["large"] = "x" * 4096
    assert await detail._private_read("wait:" + "b" * 64) is None
    assert await detail._private_read("private-channel") is None
    assert len(calls) == 2
    with pytest.raises(pairing.PairingUnavailable):
        pairing.signed_json_request(
            "POST", "http://remote.invalid/pbx/wait-details", {"subject": "private"}
        )


@pytest.mark.asyncio
async def test_signed_public_correlation_to_private_engine_to_native_attempt(
    site, tmp_path, monkeypatch
):
    """Real signer/verifier in process; only HTTPX MockTransport, no socket or ARI."""
    import httpx, time
    from types import SimpleNamespace as Obj
    from src.engine import Engine
    from src.core.models import CallSession
    from src.core.session_store import SessionStore
    from src.core.pbx_observation import PBXObservation
    from src.core.admin_request_auth import AdminRequestVerifier
    from services import (
        engine_pairing,
        chat_subscriptions,
        chat_call_feed,
        chat_operator_notices,
    )
    from services import pbx_state
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "operator")
    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    monkeypatch.setattr(detail, "_clock", lambda: stamp + 5)
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    trust = tmp_path / "trust"
    trust.mkdir(mode=0o755)
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert engine_pairing.ensure_pairing() == "paired"
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    owner = CallSession("private-channel", "private-channel")
    owner.caller_name = "Synthetic Caller"
    owner.caller_number = "15555550123"
    owner.current_action = {
        "type": "attended_transfer",
        "id": "attempt-a",
        "agent_channel_id": "private-leg",
        "answered": False,
        "decision": None,
    }
    await engine.session_store.upsert_call(owner)
    engine._attended_transfer_agent_channel_to_call_id = {"private-leg": owner.call_id}

    async def fetch(path):
        return (
            [
                {"id": owner.call_id, "state": "Up"},
                {"id": "private-leg", "state": "Ringing"},
            ]
            if path == "channels"
            else []
        )

    engine.pbx_observation = PBXObservation(
        Obj(), fetch=fetch, clock=lambda: 1.0, wall=lambda: float(stamp + 5)
    )
    engine.pbx_observation.connected(1)
    assert await engine.pbx_observation.reconcile()
    subject = engine.pbx_observation.view(
        sessions=(owner,), leg_owners={"private-leg": owner.call_id}
    )["waiters"][0]["subject"]
    engine._admin_request_verifier = AdminRequestVerifier(trust / "admin.pub")
    wait_episode(stamp, subject)
    chat_operator_notices.stage(stamp + 5)
    with store.transaction() as db:
        db.execute(
            "INSERT INTO call_feed_disclosures VALUES(?,?)",
            (actor.link_id, call_feed_actions._scope(actor)),
        )
    real = httpx.AsyncClient
    paths = []

    async def handler(request):
        paths.append(request.url.path)

        async def chunks(_):
            yield request.content

        incoming = Obj(
            method=request.method,
            raw_path=request.url.raw_path.decode(),
            content_length=len(request.content),
            headers=request.headers,
            content=Obj(iter_chunked=chunks),
            transport=Obj(get_extra_info=lambda _: ("127.0.0.1", 15000)),
        )
        response = await (
            engine._pbx_state_handler(incoming)
            if request.url.path == "/pbx/state"
            else engine._pbx_wait_details_handler(incoming)
        )
        return httpx.Response(
            response.status,
            headers=response.headers,
            stream=httpx.ByteStream(response.body),
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real(**kwargs, transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(
        detail, "model_loopback_targets", lambda path: ["http://127.0.0.1:15000" + path]
    )
    monkeypatch.setattr(
        pbx_state,
        "model_loopback_targets",
        lambda path: ["http://127.0.0.1:15000" + path],
    )
    monkeypatch.setattr(
        detail,
        "PBXStateClient",
        lambda: pbx_state.PBXStateClient(clock=lambda: float(stamp + 5)),
    )
    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    attempt = await exchange(
        "attempt", receipt=claim["receipt"], operator_buttons=["wait_details"]
    )
    assert paths == ["/pbx/state", "/pbx/wait-details"]
    assert "Synthetic Caller" in json.dumps(attempt) and "15555550123" in json.dumps(
        attempt
    )
    with store.transaction() as db:
        dump = "\n".join(db.iterdump())
        assert not any(
            value in dump
            for value in (
                "Synthetic Caller",
                "15555550123",
                "private-channel",
                "private-leg",
                owner.history_record_id,
            )
        )


@pytest.mark.asyncio
async def test_revoked_during_private_projection_is_held_before_native_payload(
    site, monkeypatch
):
    from services import chat_call_feed, chat_subscriptions, chat_operator_notices
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "operator")
    store.create("backup-admin", "synthetic-password", "admin", ())
    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(detail, "_clock", lambda: stamp + 5)
    wait_episode(stamp)
    chat_operator_notices.stage(stamp + 5)
    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])

    async def projection(*a):
        store.update(admin.id, role="viewer")
        return detail.PrivateText("Synthetic Caller · 15555550123", stamp + 5)

    monkeypatch.setattr(detail, "private_text", projection)
    attempt = await exchange(
        "attempt", receipt=claim["receipt"], operator_buttons=["wait_details"]
    )
    assert attempt == {"state": "held"}


@pytest.mark.asyncio
async def test_old_bot_offer_is_plain_generic_text_with_scoped_manual_read(
    site, monkeypatch
):
    from services import chat_call_feed, chat_subscriptions, chat_operator_notices
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "operator")
    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(detail, "_clock", lambda: stamp + 5)
    wait_episode(stamp)
    chat_operator_notices.stage(stamp + 5)
    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    attempt = await exchange("attempt", receipt=claim["receipt"])
    assert "card" not in attempt and "/waitdetails " in attempt["text"]
    assert not any(
        value in attempt["text"]
        for value in ("Synthetic Caller", "15555550123", "wait:")
    )
    token = attempt["text"].split("/waitdetails ")[1].split(".")[0]
    reply = await detail.dispatch(actor, "/waitdetails " + token)
    assert reply.body["kind"] == "text" and reply.protection == "notice"
    assert "/waitdetails " + token in reply.body["text"]
    with store.transaction() as db:
        assert "/waitdetails" not in "\n".join(db.iterdump())


def test_operator_presentation_caps_are_bounded_unique_and_no_authority():
    from services.chat_subscriptions import Attempt
    from .installations import source
    from pydantic import ValidationError

    base = {
        "channel": "telegram",
        "generation": 1,
        "installation_binding": "a" * 32,
        "op": "attempt",
        "receipt": "A" * 43,
    }
    assert Attempt.model_validate(base).operator_buttons == []
    for actions in (["wait_details"] * 2, ["arbitrary"], ["wait_details"] * 5):
        with pytest.raises(ValidationError):
            Attempt.model_validate({**base, "operator_buttons": actions})


@pytest.mark.parametrize(
    "change",
    ["confirmed", "changed", "ended", "stale", "unavailable", "old_projection"],
)
def test_private_wait_delivery_rechecks_binding_outside_sqlite_write(
    site, signed, monkeypatch, change
):
    from .test_call_feed_actions import stage, payload

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    monkeypatch.setattr(detail, "_current_proof", lambda *args: {})
    monkeypatch.setattr(call_feed_actions, "_disclosed", lambda _: True)
    state = {"digest": "b" * 64, "mode": "confirmed"}

    async def live(*args):
        # The async read seam is reached with no accounts write transaction held.
        with store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        if state["mode"] == "ended":
            return None
        if state["mode"] == "unavailable":
            raise TimeoutError()
        return detail.PrivateText(
            "Caller ID: Synthetic Caller · 15555550123.",
            detail._clock() - (60 if state["mode"] == "stale" else 0),
            state["digest"],
        )

    monkeypatch.setattr(detail, "private_text", live)
    issued = stage(signed, "/waitdetails " + "a" * 32).json()
    assert "15555550123" in issued["text"]
    state["mode"] = change
    if change == "changed":
        state["digest"] = "c" * 64
    if change == "old_projection":
        expired = detail._clock() + 20
        monkeypatch.setattr(detail, "_clock", lambda: expired)
    check = {
        key: value
        for key, value in payload("").items()
        if key not in {"text", "want_receipt"}
    }
    check.update(kind="check_delivery", receipt=issued["receipt"])
    assert signed("/internal/chat/message", check).json()["accepted"] is (
        change == "confirmed"
    )

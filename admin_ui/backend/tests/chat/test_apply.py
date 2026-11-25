"""An application decision must originate in an exact card delivered to this account."""

import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from .installations import activate, source
from services import chat_approval, chat_authority, chat_links
from services.accounts import AccountStore
from services.principal import Principal


@pytest.fixture
def people(tmp_path, monkeypatch):
    import auth

    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    principals = []
    for i, role in enumerate(("admin", "admin", "viewer")):
        a = store.create("reviewer" + str(i), "fictional-password", role, ())
        uid = str(1111 + i)
        assert chat_links.redeem(
            "telegram", uid, chat_links.issue(a.id, "telegram")["code"], **source()
        )
        principals.append(
            chat_authority.resolve(
                "telegram",
                uid,
                generation=source()["generation"],
                installation_binding=source()["installation_binding"],
            )
        )
    return store, principals


def ref():
    return {"action": "apply", "id": "a" * 32, "version": 1, "hash": "b" * 64}


def card(store, p, room, *, native="101", receipt="z" * 32, finish=True):
    turn = chat_approval.begin_turn(p, room)
    with store.transaction() as db:
        chat_approval.stage(db, p, room, receipt, turn, ref())
        if finish:
            chat_approval.displayed(db, p, room, receipt, native)
    return turn


def consume(store, p, room, **proof):
    with store.transaction() as db:
        return chat_approval.take(db, store, p, room, **proof)


def test_application_authority_requires_actual_current_linked_admin_and_full_dm(people):
    store, (p, other, viewer) = people
    assert chat_approval.eligible(p)
    assert not chat_approval.eligible(viewer)
    fake = Principal(
        "service", "assistant", "assistant", p.capabilities, True, on_behalf_of=p.on_behalf_of
    )
    assert not chat_approval.eligible(fake)
    assert not chat_approval.eligible(p.on_behalf_of)
    card(store, p, p.external_id)
    assert (
        consume(store, other, other.external_id, action="apply", native="101", proof=ref()) is None
    )
    assert (
        consume(store, viewer, viewer.external_id, action="apply", native="101", proof=ref())
        is None
    )
    assert consume(store, p, p.external_id, action="apply", native="wrong", proof=ref()) is None
    assert (
        consume(
            store, p, p.external_id, action="apply", native="101", proof={**ref(), "version": 2}
        )
        is None
    )
    assert consume(store, p, p.external_id, action="apply", native="101", proof=ref()) == ref()
    assert consume(store, p, p.external_id, action="apply", native="101", proof=ref()) is None


def test_only_a_delivered_card_can_be_the_first_subsequent_message(people):
    store, (p, _, __) = people
    room = p.external_id
    card(store, p, room, finish=False)
    assert consume(store, p, room, action="apply", native=None, proof=None) is None
    # Delivery of an earlier ask after another message arrived is never implicit.
    with store.transaction() as db:
        chat_approval.displayed(db, p, room, "z" * 32, "101")
    assert consume(store, p, room, action="apply", native=None, proof=None) is None
    card(store, p, room, native="202", receipt="y" * 32)
    chat_approval.begin_turn(p, room)
    assert consume(store, p, room, action="apply", native=None, proof=None) is None
    card(store, p, room, native="303", receipt="x" * 32)
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda _: consume(
                    store, p, room, action="apply", native="303", proof=ref(), implicit=True
                ),
                range(2),
            )
        )
    assert results.count(ref()) == 1 and results.count(None) == 1


def test_revocation_after_delivery_stales_the_exact_card(people):
    store, (p, _, __) = people
    card(store, p, p.external_id)
    with store.transaction() as db:
        db.execute("UPDATE accounts SET disabled=1 WHERE id=?", (p.on_behalf_of.id,))
    assert consume(store, p, p.external_id, action="apply", native="101", proof=ref()) is None


@pytest.fixture
def draft(people, tmp_path, monkeypatch):
    from agents_store import AgentsStore
    from assistant import proposals
    import settings

    store, (person, _, __) = people
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))
    (tmp_path / "base.yaml").write_text(
        "default_provider: local\nproviders:\n  local:\n    enabled: true\n"
    )
    (tmp_path / "local.yaml").write_text("{}\n")
    with AgentsStore() as agents:
        agents.create(
            display_name="Desk", slug="desk", provider="local", prompt="Help.", greeting="Welcome"
        )
    item = proposals.create(
        "agent_update",
        "agent:desk",
        [{"path": "greeting", "before": "Welcome", "after": "Hello"}],
        {"greeting": "Use the new welcome."},
        "Desk greeting",
        requested_by=person.on_behalf_of,
        requested_via="telegram",
    )
    bound = {
        "action": "apply",
        "id": item["id"],
        "version": item["version"],
        "hash": item["content_hash"],
    }
    return store, person, bound


def delivered(store, p, bound, native):
    token = chat_approval.begin_turn(p, p.external_id)
    import secrets

    receipt = secrets.token_urlsafe(24)
    with store.transaction() as db:
        chat_approval.stage(db, p, p.external_id, receipt, token, bound)
        chat_approval.displayed(db, p, p.external_id, receipt, native)


def test_real_agent_approval_and_undo_have_one_revision_and_attributed_audit(draft):
    from services.revisions import RevisionStore
    from agents_store import AgentsStore

    store, p, bound = draft
    delivered(store, p, bound, "3")
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda _: chat_approval.decide(
                    p, p.external_id, action="apply", native="3", proof=bound
                ),
                range(2),
            )
        )
    approved = [r for r in results if r and r.get("revision")]
    assert len(approved) == 1
    revision = approved[0]["revision"]
    assert RevisionStore().get(revision).approved_by == p.on_behalf_of.id
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM assistant_actions WHERE kind='approval' AND result='approved' AND channel='telegram' AND account_id=? AND revision=?",
                (p.on_behalf_of.id, revision),
            ).fetchone()[0]
            == 1
        )
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Hello"
    undo = {**bound, "action": "undo", "version": revision}
    delivered(store, p, undo, "4")
    reverted = chat_approval.decide(p, p.external_id, action="undo", native="4", proof=undo)
    assert reverted and reverted["revision"] > revision
    assert not chat_approval.decide(p, p.external_id, action="undo", native="4", proof=undo)
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"
    with store.transaction() as db:
        audit = db.execute(
            "SELECT result FROM assistant_actions WHERE kind='approval' AND revision=?",
            (reverted["revision"],),
        ).fetchone()
    assert audit["result"] == "undone"


def test_after_proposal_edit_the_delivered_hash_cannot_apply(draft):
    from assistant import proposals
    from agents_store import AgentsStore

    store, p, bound = draft
    delivered(store, p, bound, "7")
    proposals.revise(
        bound["id"],
        [{"path": "greeting", "before": "Welcome", "after": "New value"}],
        {"greeting": "Change it."},
        by=p.on_behalf_of,
    )
    assert not chat_approval.decide(p, p.external_id, action="apply", native="7", proof=bound)
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"


@pytest.fixture
def signed(tmp_path):
    """Real ephemeral Ed25519 verification; no bot package import into Core."""
    import json, secrets, time
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from services.route_policy import enforce
    from services.chat_boundary import ChatBoundary, ChatVerifier
    from api import proposals, chat_gateway

    key = Ed25519PrivateKey.generate()
    pub = tmp_path / "signer.pub"
    pub.write_bytes(key.public_key().public_bytes_raw())
    pub.chmod(0o644)
    now = time.time()
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(proposals.chat_router)
    app.include_router(chat_gateway.router)
    app.add_middleware(
        ChatBoundary, verifier=ChatVerifier(pub, clock=lambda: now), peer_ip="172.31.248.2"
    )
    now += 1

    async def ingress(scope, receive, send):
        await app({**scope, "ava.socket_peer": ("172.31.248.2", 4555)}, receive, send)

    client = TestClient(ingress)

    def post(path, payload, *, extra=None):
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        timestamp = f"{now:.9f}"
        nonce = secrets.token_hex(16)
        digest = hashlib.sha256(raw).hexdigest()
        signature = key.sign(f"POST\n{path}\n{digest}\n{timestamp}\n{nonce}".encode()).hex()
        headers = {
            "Content-Type": "application/json",
            "X-AVA-Nonce": nonce,
            "X-AVA-Timestamp": timestamp,
            "X-AVA-Signature": signature,
            "X-AVA-Content-SHA256": digest,
        }
        return client.post(path, headers={**headers, **(extra or {})}, content=raw)

    return post


def wire(p):
    return {
        "channel": p.channel,
        "generation": p.generation,
        "installation_binding": p.installation_binding,
        "external_id": p.external_id,
        "conversation_id": p.external_id,
        "is_group": False,
    }


def test_real_signed_approval_requires_native_delivery_and_current_authority(draft, people, signed):
    from agents_store import AgentsStore
    from services import bot_control

    store, p, ref = draft
    _, (same, other, viewer) = people
    route = "/internal/chat/proposal-decision"
    msg = "/internal/chat/message"
    proof = {"action": "apply", "native": "8", "proof": ref}
    turn = chat_approval.begin_turn(p, p.external_id)
    receipt = bot_control.issue_receipt(p, p.external_id, turn=turn, decision=ref)
    assert not signed(route, {**wire(p), **proof}).json().get("receipt")
    assert signed(msg, {**wire(p), "kind": "check_delivery", "receipt": receipt}).json() == {
        "accepted": True
    }
    assert signed(
        msg, {**wire(p), "kind": "delivered", "receipt": receipt, "native_ref": "8"}
    ).json() == {"accepted": True}
    for who in (other, viewer):
        assert not signed(route, {**wire(who), **proof}).json().get("receipt")
    from services import api_tokens, service_identities

    issued = api_tokens.issue(
        store,
        name="read",
        scopes=["calls.read"],
        expires_at=None,
        actor=p.on_behalf_of.name,
        creator_id=p.on_behalf_of.id,
    )
    assistant = service_identities.issue_service_token("assistant")
    assert (
        api_tokens.verify_token(issued["token"])
        and service_identities.verify_service_token(assistant) == "assistant"
    )
    for credential in (assistant, issued["token"]):
        assert (
            signed(
                route, {**wire(p), **proof}, extra={"authorization": "Bearer " + credential}
            ).status_code
            == 403
        )
    group = {**wire(p), "is_group": True, "group_id": "-123", "conversation_id": "-123"}
    assert not signed(route, {**group, **proof}).json().get("receipt")
    assert (
        not signed(route, {**wire(p), **proof, "proof": {**ref, "hash": "d" * 64}})
        .json()
        .get("receipt")
    )
    result = signed(route, {**wire(p), **proof}).json()
    assert result["card"]["kind"] == "change_applied" and result["receipt"]
    assert not signed(route, {**wire(p), **proof}).json().get("receipt")
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Hello"


def review_and_deliver(signed, person, bound, native):
    path = "/internal/chat/message"
    reviewed = signed(
        path, {**wire(person), "text": "review proposal " + bound["id"], "want_receipt": True}
    ).json()
    assert reviewed["card"]["buttons"][0]["hash"] == bound["hash"]
    for kind in ("check_delivery", "delivered"):
        args = {"native_ref": native} if kind == "delivered" else {}
        assert signed(
            path, {**wire(person), "kind": kind, "receipt": reviewed["receipt"], **args}
        ).json() == {"accepted": True}


def test_two_signed_admins_approving_independent_deliveries_write_once(draft, people, signed):
    from services.revisions import RevisionStore

    store, p, ref = draft
    _, (_, other, _) = people
    route = "/internal/chat/proposal-decision"
    for person, native in ((p, "23"), (other, "31")):
        review_and_deliver(signed, person, ref, native)

    def approve(args):
        person, native = args
        return signed(
            route, {**wire(person), "action": "apply", "native": native, "proof": ref}
        ).json()

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(approve, ((p, "23"), (other, "31"))))
    assert sum("receipt" in answer for answer in answers) == 1
    with store.transaction() as db:
        rows = db.execute(
            "SELECT account_id,channel,revision FROM assistant_actions WHERE kind='approval'"
        ).fetchall()
    assert len(rows) == 1
    revision = RevisionStore().get(rows[0]["revision"])
    assert revision.approved_by == rows[0]["account_id"] and revision.actor_id.endswith(
        " via telegram"
    )


def test_signed_implicit_requires_the_bound_first_subsequent_event(draft, signed):
    _, p, ref = draft
    route = "/internal/chat/proposal-decision"
    review_and_deliver(signed, p, ref, "61")
    assert not signed(route, {**wire(p), "action": "apply"}).json().get("receipt")
    # The unbound attempt was itself a new message.
    assert (
        not signed(
            route, {**wire(p), "action": "apply", "native": "61", "proof": ref, "implicit": True}
        )
        .json()
        .get("receipt")
    )
    review_and_deliver(signed, p, ref, "62")
    # A later review is another turn. The previous card still supports an explicit reply.
    review_and_deliver(signed, p, ref, "63")
    assert (
        not signed(
            route, {**wire(p), "action": "apply", "implicit": True, "proof": ref, "native": "62"}
        )
        .json()
        .get("receipt")
    )
    assert (
        signed(route, {**wire(p), "action": "apply", "native": "62", "proof": ref})
        .json()
        .get("receipt")
    )


def test_signed_handshake_recovers_activity_after_committed_change(draft, signed, monkeypatch):
    from assistant import proposals

    store, p, ref = draft
    review_and_deliver(signed, p, ref, "51")
    with monkeypatch.context() as lost:
        lost.setattr(
            chat_approval,
            "_record",
            lambda *args: (_ for _ in ()).throw(OSError("synthetic interruption")),
        )
        with pytest.raises(OSError):
            signed(
                "/internal/chat/proposal-decision",
                {**wire(p), "action": "apply", "native": "51", "proof": ref},
            )
    assert proposals.get(ref["id"])["state"] == "approved"
    for _ in range(2):
        assert signed("/internal/chat/control", {"op": "handshake", "api_version": 2}).json()[
            "compatible"
        ]
    with store.transaction() as db:
        assert (
            db.execute("SELECT count(*) FROM assistant_actions WHERE kind='approval'").fetchone()[0]
            == 1
        )
    assert (
        not signed(
            "/internal/chat/proposal-decision",
            {**wire(p), "action": "apply", "native": "51", "proof": ref},
        )
        .json()
        .get("receipt")
    )


@pytest.mark.parametrize("reads", [False, True], ids=["qualified-draft", "read-barrier"])
def test_signed_model_message_uses_real_qualified_draft_pipeline(draft, signed, monkeypatch, reads):
    import assistant.settings
    from assistant import runtime, gate, proposals
    from src.core.assistant_model import _validate

    _, p, existing = draft
    settings = lambda **_: {
        "enabled": True,
        "provider": "fixture",
        "model": "qualified",
        "qualification": "c" * 64,
    }
    monkeypatch.setattr(assistant.settings, "settings", settings)
    monkeypatch.setattr(runtime, "settings", settings)
    monkeypatch.setattr(
        gate, "is_open", lambda *identity: identity == ("fixture", "qualified", "c" * 64)
    )
    update = {
        "name": "propose_agent_update",
        "arguments": {
            "slug": "desk",
            "changes": {"greeting": "Hello there"},
            "reasons": {"greeting": "Welcome the visitor."},
        },
    }
    ops = ([{"name": "list_agents", "arguments": {}}] if reads else []) + [update, update, None]
    seen = []

    async def complete(wire):
        _validate(wire)
        seen.append(wire)
        step = ops.pop(0)
        message = (
            {"tool_calls": [dict(step, id="step" + str(len(seen)))]}
            if step
            else {"content": "Finished."}
        )
        return {
            "provider": "fixture",
            "model": "qualified",
            "qualification": "c" * 64,
            "model_binding": "f" * 64,
            "message": {"role": "assistant", **message},
        }

    monkeypatch.setattr(runtime, "_complete", complete)
    answer = signed(
        "/internal/chat/message",
        {**wire(p), "text": "Draft an update for Desk.", "want_receipt": True},
    ).json()
    rows = [r for r in proposals.list() if r["id"] != existing["id"]]
    assert len(seen) == (4 if reads else 3)
    if reads:
        assert answer["kind"] == "text" and not rows
    else:
        assert (
            len(rows) == 1
            and rows[0]["requested_by"] == p.on_behalf_of.id
            and rows[0]["requested_via"] == "telegram"
        )
        assert answer["card"]["buttons"][0]["hash"] == rows[0]["content_hash"]
        assert any(
            "Welcome" in v and "Hello there" in v
            for k, v in answer["card"]["fields"]
            if k == "greeting"
        )


@pytest.mark.parametrize("reason", ["expired", "edited", "superseded"])
def test_signed_changed_or_expired_card_refuses(draft, signed, reason):
    from assistant import proposals
    from services.revisions import RevisionStore

    _, p, ref = draft
    review_and_deliver(signed, p, ref, "82")
    if reason == "expired":
        with RevisionStore()._connect() as db:
            db.execute(
                "UPDATE proposals SET expires_at='2001-01-01T00:00:00Z' WHERE id=?", (ref["id"],)
            )
    elif reason == "edited":
        proposals.revise(
            ref["id"],
            [{"path": "greeting", "before": "Welcome", "after": "Revised"}],
            {"greeting": "A new version."},
            by=p.on_behalf_of,
        )
    else:
        proposals.supersede_for("agent:desk")
    result = signed(
        "/internal/chat/proposal-decision",
        {**wire(p), "action": "apply", "native": "82", "proof": ref},
    ).json()
    assert "receipt" not in result


def test_signed_undo_refuses_after_intervening_field_edit(draft, signed):
    from agents_store import AgentsStore

    store, p, ref = draft
    review_and_deliver(signed, p, ref, "91")
    route = "/internal/chat/proposal-decision"
    message = "/internal/chat/message"
    result = signed(route, {**wire(p), "action": "apply", "native": "91", "proof": ref}).json()
    undo_button = result["card"]["buttons"][0]
    for kind in ("check_delivery", "delivered"):
        assert signed(
            message, {**wire(p), "kind": kind, "receipt": result["receipt"], "native_ref": "92"}
        ).json()["accepted"]
    with AgentsStore() as agents:
        agents.update("desk", greeting="Operator edit")
    undo = {**ref, "action": "undo", "version": undo_button["version"]}
    assert (
        not signed(route, {**wire(p), "action": "undo", "native": "92", "proof": undo})
        .json()
        .get("receipt")
    )
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Operator edit"
    with store.transaction() as db:
        assert (
            db.execute("SELECT count(*) FROM assistant_actions WHERE kind='approval'").fetchone()[0]
            == 1
        )


def test_signed_apply_notifies_only_other_subscribed_admin(
    draft, people, signed, monkeypatch, tmp_path
):
    import time
    from services import alerts, chat_subscriptions as reports

    _, p, ref = draft
    _, (_, other, viewer) = people
    monkeypatch.setattr(alerts, "_path", lambda: tmp_path / "alerts.db")
    now = int(time.time())
    monkeypatch.setattr(reports, "_now", lambda: now - 30)
    handles = {
        who.on_behalf_of.id: reports.subscribe(
            who.on_behalf_of.id, reports.ReportInput(link_id=who.link_id, kind="alert")
        )["handle"]
        for who in (p, other, viewer)
    }
    review_and_deliver(signed, p, ref, "37")
    approval = signed(
        "/internal/chat/proposal-decision",
        {**wire(p), "action": "apply", "native": "37", "proof": ref},
    ).json()
    revision = approval["card"]["buttons"][0]["version"]
    monkeypatch.setattr(reports, "_now", lambda: now + 5)

    def post(op, **fields):
        return signed(
            "/internal/chat/deliveries", {"channel": "telegram", **source(), "op": op, **fields}
        ).json()

    handle = handles[other.on_behalf_of.id]
    assert post("list") == {"items": [{"handle": handle, "state": "due"}]}
    lease = post("claim", handle=handle)
    delivery = post("attempt", receipt=lease["receipt"])
    assert delivery["destination"] == other.external_id and str(revision) in delivery["text"]
    assert all(v not in delivery["text"] for v in ("Desk", "Welcome", "Hello"))
    assert post("finish", receipt=lease["receipt"], outcome="sent") == {"state": "sent"}
    assert post("list") == {"items": []}


def test_slack_card_stays_in_its_delivered_thread_room_and_installation(draft, signed):
    store, owner, proof = draft
    generation = 1
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_channel_settings SET enabled=1,generation=? WHERE channel='slack'",
            (generation,),
        )
        binding = chat_links.bind_verified(db, "slack", "synthetic-install", generation)
    identity = {
        "channel": "slack",
        "external_id": "U001",
        "conversation_id": "D001",
        "is_group": False,
        "thread_ts": "100.000001",
        "generation": generation,
        "installation_binding": binding,
    }
    code = chat_links.issue(owner.on_behalf_of.id, "slack")["code"]
    assert signed("/internal/chat/redeem", {**identity, "code": code}).json()["linked"]
    msg = "/internal/chat/message"
    result = signed(
        msg, {**identity, "text": "review proposal " + proof["id"], "want_receipt": True}
    ).json()
    native = "200.000001"
    for kind in ("check_delivery", "delivered"):
        assert signed(
            msg, {**identity, "kind": kind, "receipt": result["receipt"], "native_ref": native}
        ).json()["accepted"]
    request = {**identity, "action": "apply", "native": native, "proof": proof}
    for wrong in (
        {"thread_ts": "100.000002"},
        {"conversation_id": "D002"},
        {"installation_binding": "0" * 32},
        {"generation": 2},
    ):
        assert (
            "receipt" not in signed("/internal/chat/proposal-decision", {**request, **wrong}).json()
        )
    assert (
        signed("/internal/chat/proposal-decision", request).json()["card"]["kind"]
        == "change_applied"
    )


def test_signed_decision_observes_existing_per_account_chat_limit(draft, signed):
    store, p, ref = draft
    review_and_deliver(signed, p, ref, "81")
    for _ in range(chat_authority.PER_ACCOUNT):
        chat_authority.admit(p.on_behalf_of.id, p.channel)
    result = signed(
        "/internal/chat/proposal-decision",
        {**wire(p), "action": "apply", "native": "81", "proof": ref},
    ).json()
    assert result == {"kind": "text", "text": "Too many requests. Please try again later."}
    with store.transaction() as db:
        assert not db.execute("SELECT id FROM assistant_actions WHERE kind='approval'").fetchone()


@pytest.mark.parametrize("section,action", [("vad", "Restart"), ("barge_in", "Reload")])
def test_signed_setting_receipt_explains_existing_apply_plan(draft, signed, section, action):
    import settings
    from pathlib import Path
    from assistant.proposal_apply import prepare
    from assistant import proposals

    _, p, _ = draft
    field = "enhanced_enabled" if section == "vad" else "enabled"
    base = Path(settings.CONFIG_PATH)
    base.write_text(base.read_text() + f"{section}:\n  {field}: true\n")
    changes = prepare("setting_change", "yaml", {section: {field: False}}, validate_only=True)
    item = proposals.create(
        "setting_change",
        "yaml",
        changes,
        {section + "." + field: "Change this setting."},
        "Review setting",
        requested_by=p.on_behalf_of,
        requested_via="telegram",
    )
    ref = {
        "id": item["id"],
        "action": "apply",
        "version": item["version"],
        "hash": item["content_hash"],
    }
    review_and_deliver(signed, p, ref, "104")
    result = signed(
        "/internal/chat/proposal-decision",
        {**wire(p), "action": "apply", "native": "104", "proof": ref},
    ).json()
    assert action in dict(result["card"]["fields"])["Next step"]

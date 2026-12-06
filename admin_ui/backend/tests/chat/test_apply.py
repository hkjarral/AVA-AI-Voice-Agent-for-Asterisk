"""An application decision must originate in an exact card delivered to this account."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from .installations import activate, source
from services import chat_approval, chat_authority, chat_links
from services.accounts import AccountStore
from services.principal import Principal


def _fixture_settings(**_):
    return {"enabled": True, "provider": "fixture"}


async def _fixture_complete(body):
    """A fixture model that asks for the named proposal's card in the operator's own words."""
    import re
    from admin_ui.backend.tests.assistant.draft_quote_fixtures import quotations
    asked = next((m["content"] for m in reversed(body["messages"]) if m["role"] == "user"), "")
    found = re.search(r"show proposal ([0-9a-f]{32})", asked)
    tools = {t["function"]["name"] for t in body.get("tools", [])}
    message = {"role": "assistant", "content": "I can help with that."}
    if found and "request_action" in tools:
        words = "show proposal " + found.group(1)
        args = {"name": "proposal.apply", "inputs": {"id": found.group(1)}}
        args["operator_quotes"] = quotations("request_action", args, (words,), [])
        message = {"role": "assistant", "content": None,
                   "tool_calls": [{"id": "c1", "name": "request_action", "arguments": args}]}
    from admin_ui.backend.tests.assistant.draft_quote_fixtures import quote_completion
    if "tool_calls" in message:
        message["tool_calls"]=quote_completion(message["tool_calls"],body,declare_intent=True)
    return {"provider": "fixture", "model": "local", "model_binding": "f" * 64, "message": message}


from contextlib import contextmanager


@contextmanager
def _proposal_model():
    # Phrase commands are gone: the card for a named proposal comes through Ask AVA.
    from assistant import runtime
    saved = runtime.settings, runtime._complete
    runtime.settings, runtime._complete = _fixture_settings, _fixture_complete
    try:
        yield
    finally:
        runtime.settings, runtime._complete = saved


@pytest.fixture(autouse=True)
def proposal_model(monkeypatch):
    from assistant import runtime
    monkeypatch.setattr(runtime, "settings", _fixture_settings)
    monkeypatch.setattr(runtime, "_complete", _fixture_complete)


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
    grant(person, bound)
    return store, person, bound


def grant(person, bound):
    assert chat_approval.allow_review_from_browser(
        person.on_behalf_of, person.link_id, bound["id"], bound["version"], bound["hash"]
    )


def acknowledge(signed, identity, notice):
    for kind in ("check_delivery", "delivered"):
        assert signed(
            "/internal/chat/message", {**identity, "kind": kind, "receipt": notice["receipt"]}
        ).json()["accepted"]


def review(signed, identity, bound):
    ask = {**identity, "text": "show proposal " + bound["id"], "want_receipt": True}
    with _proposal_model():
        reply = signed("/internal/chat/message", ask).json()
        if reply["kind"] == "text" and "stored" in reply["text"]:
            assert "card" not in reply
            acknowledge(signed, identity, reply)
            reply = signed("/internal/chat/message", ask).json()
    return reply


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
    assert len(approved) == 2 and sum(bool(r.get("replayed")) for r in approved) == 1
    assert approved[0]["revision"] == approved[1]["revision"]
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
    assert (
        chat_approval.decide(p, p.external_id, action="undo", native="4", proof=undo)["revision"]
        == reverted["revision"]
    )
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
    assert "Already applied" in signed(route, {**wire(p), **proof}).json()["text"]
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Hello"


def review_and_deliver(signed, person, bound, native):
    path = "/internal/chat/message"
    reviewed = review(signed, wire(person), bound)
    assert reviewed["card"]["buttons"][0]["hash"] == bound["hash"]
    for kind in ("check_delivery", "delivered"):
        args = {"native_ref": native} if kind == "delivered" else {}
        assert signed(
            path, {**wire(person), "kind": kind, "receipt": reviewed["receipt"], **args}
        ).json() == {"accepted": True}


@pytest.fixture
def two_admin_draft(request, monkeypatch):
    # Keep this approval race independent of accidental payment-number patterns.
    from uuid import UUID
    from assistant import proposals
    with monkeypatch.context() as scoped:
        scoped.setattr(proposals, "uuid4", lambda: UUID("a" * 32))
        return request.getfixturevalue("draft")


def test_two_signed_admins_approving_independent_deliveries_write_once(two_admin_draft, people, signed):
    from services.revisions import RevisionStore

    store, p, ref = two_admin_draft
    _, (_, other, _) = people
    route = "/internal/chat/proposal-decision"
    grant(other, ref)
    for person, native in ((p, "23"), (other, "31")):
        review_and_deliver(signed, person, ref, native)

    def approve(args):
        person, native = args
        return signed(
            route, {**wire(person), "action": "apply", "native": native, "proof": ref}
        ).json()

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(approve, ((p, "23"), (other, "31"))))
    assert all("receipt" in a for a in answers) and sum("card" in a for a in answers) == 1
    winner = next(a for a in answers if "card" in a)
    assert dict(winner["card"]["fields"])["Revision"] in next(
        a["text"] for a in answers if "text" in a
    )
    with store.transaction() as db:
        rows = db.execute(
            "SELECT account_id,channel,revision FROM assistant_actions WHERE kind='approval' AND result='approved'"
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
            db.execute(
                "SELECT count(*) FROM assistant_actions WHERE kind='approval' AND result='approved'"
            ).fetchone()[0]
            == 1
        )
    assert (
        signed(
            "/internal/chat/proposal-decision",
            {**wire(p), "action": "apply", "native": "51", "proof": ref},
        )
        .json()
        .get("receipt")
    )


@pytest.mark.parametrize("reads", [False, True], ids=["qualified-draft", "isolated-after-read"])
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
    ops = ([{"name": "list_agents", "arguments": {"declared_intent":"action:propose_agent_update"}}] if reads else []) + [update, update, update, None]
    seen = []

    async def complete(wire):
        _validate(wire)
        seen.append(json.loads(json.dumps(wire)))
        step = ops.pop(0)
        message = (
            {"tool_calls": [dict(step, id="step" + str(len(seen)))]}
            if step
            else {"content": "Finished."}
        )
        from admin_ui.backend.tests.assistant.draft_quote_fixtures import quote_completion
        if "tool_calls" in message:
            message["tool_calls"]=quote_completion(message["tool_calls"],wire,declare_intent=True)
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
        {**wire(p), "text": "Make the Desk greeting say Hello there.", "want_receipt": True},
    ).json()
    rows = [r for r in proposals.list() if r["id"] != existing["id"]]
    assert len(seen) == (5 if reads else 4)
    clean = seen[2 if reads else 1]
    assert len(clean["messages"]) == 2
    assert json.loads(clean["messages"][1]["content"])["operator_messages"] == ["Make the Desk greeting say Hello there."]
    assert not any(message["role"] == "tool" for message in clean["messages"])
    assert (
        len(rows) == 1
        and rows[0]["requested_by"] == p.on_behalf_of.id
        and rows[0]["requested_via"] == "telegram"
    )
    assert "stored" in answer["text"] and "Hello there" not in str(answer)
    acknowledge(signed, wire(p), answer)
    answer = review(signed, wire(p), {"id": rows[0]["id"]})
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
            db.execute(
                "SELECT count(*) FROM assistant_actions WHERE kind='approval' AND result='approved'"
            ).fetchone()[0]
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
    linked = signed("/internal/chat/redeem", {**identity, "code": code}).json()
    assert linked["linked"] and linked["memory_welcome"]
    msg = "/internal/chat/message"
    welcome = signed(msg, {**identity, "text": "/feed welcome", "want_receipt": True}).json()
    for kind in ("check_delivery", "delivered"):
        assert signed(msg, {**identity, "kind": kind, "receipt": welcome["receipt"]}).json()["accepted"]
    requester = chat_authority.resolve(
        "slack", "U001", generation=generation, installation_binding=binding
    )
    grant(requester, proof)
    result = review(signed, identity, proof)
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
        assert not db.execute(
            "SELECT id FROM assistant_actions WHERE kind='approval' AND result='approved'"
        ).fetchone()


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
    grant(p, ref)
    review_and_deliver(signed, p, ref, "104")
    result = signed(
        "/internal/chat/proposal-decision",
        {**wire(p), "action": "apply", "native": "104", "proof": ref},
    ).json()
    assert action in dict(result["card"]["fields"])["Next step"]


def test_known_refused_sender_has_only_metadata_in_activity(draft, people, signed):
    from services import assistant_actions

    _, p, proof = draft
    _, (_, other, viewer) = people
    for sender in (p, other, viewer):
        response = signed(
            "/internal/chat/proposal-decision",
            {**wire(sender), "action": "apply", "native": "missing", "proof": proof},
        )
        assert "receipt" not in response.json()
    rows = assistant_actions.recent()["actions"]
    held = [row for row in rows if row["kind"] == "approval" and row["result"] == "withheld"]
    assert {row["actor"] for row in held} == {x.on_behalf_of.name for x in (p, other, viewer)}
    assert all(
        row["channel"] == "telegram" and not row["message_text"] and not row["revision"]
        for row in held
    )


def test_plain_id_and_same_channel_without_own_request_never_disclose(draft, people, signed):
    _, p, proof = draft
    _, (_, other, viewer) = people
    for who in (other, viewer):
        response = signed(
            "/internal/chat/message",
            {**wire(who), "text": "show proposal " + proof["id"], "want_receipt": True},
        ).json()
        assert "card" not in response and "Welcome" not in str(response)
    # An admin can authorize their own specific link from their own browser only.
    assert not chat_approval.allow_review_from_browser(
        p, other.link_id, proof["id"], proof["version"], proof["hash"]
    )
    assert not chat_approval.allow_review_from_browser(
        p.on_behalf_of, other.link_id, proof["id"], proof["version"], proof["hash"]
    )
    assert chat_approval.allow_review_from_browser(
        other.on_behalf_of, other.link_id, proof["id"], proof["version"], proof["hash"]
    )
    review_and_deliver(signed, other, proof, "grant")


def test_failed_undo_keeps_card_and_clears_unwritten_intent(draft, monkeypatch):
    from services import config_undo
    from services.revisions import RevisionStore
    from types import SimpleNamespace

    store, p, proof = draft
    delivered(store, p, proof, "1")
    result = chat_approval.decide(p, p.external_id, action="apply", native="1", proof=proof)
    undo = {**proof, "action": "undo", "version": result["revision"]}
    delivered(store, p, undo, "2")
    with monkeypatch.context() as m:
        m.setattr(config_undo, "undo_revision", lambda *a: SimpleNamespace(ok=False))
        assert not chat_approval.decide(p, p.external_id, action="undo", native="2", proof=undo)
    with RevisionStore()._connect() as db:
        assert db.execute("SELECT count(*) FROM chat_decision_outbox").fetchone()[0] == 0
    assert (
        chat_approval.decide(p, p.external_id, action="undo", native="2", proof=undo)["revision"]
        > result["revision"]
    )


def test_each_review_and_result_carries_disclosure_and_owner_undo_window(draft, signed):
    _, p, proof = draft
    review = signed(
        "/internal/chat/message",
        {**wire(p), "text": "show proposal " + proof["id"], "want_receipt": True},
    ).json()
    assert (
        "greeting" in review["text"] and "stored" in review["text"] and "Telegram" in review["text"]
    )
    assert "Welcome" not in str(review) and "Desk" not in str(review) and "card" not in review
    pending = signed(
        "/internal/chat/message",
        {**wire(p), "text": "show proposal " + proof["id"], "want_receipt": True},
    ).json()
    assert "card" not in pending
    acknowledge(signed, wire(p), review)
    review_and_deliver(signed, p, proof, "9")
    result = signed(
        "/internal/chat/proposal-decision",
        {**wire(p), "action": "apply", "native": "9", "proof": proof},
    ).json()
    fields = dict(result["card"]["fields"])
    assert "10 minutes" in fields["Undo"] and "you" in fields["Undo"].lower()
    assert "bot service" in fields["Chat approval"]


def test_daily_fifth_slot_is_shared_and_undo_is_available(draft, people, monkeypatch):
    from assistant import proposals
    from agents_store import AgentsStore

    _, (_, second, _) = people
    store, first, _ = draft
    with store.transaction() as db:
        db.execute("UPDATE chat_channel_settings SET enabled=1,generation=1 WHERE channel='slack'")
        binding = chat_links.bind_verified(db, "slack", "synthetic-install", 1)
    assert chat_links.redeem(
        "slack",
        "U002",
        chat_links.issue(second.on_behalf_of.id, "slack")["code"],
        generation=1,
        installation_binding=binding,
    )
    second = chat_authority.resolve("slack", "U002", generation=1, installation_binding=binding)
    now = [(int(chat_approval._now()) // 86400 + 1) * 86400 - 8]
    monkeypatch.setattr(chat_approval, "_now", lambda: now[0])

    def new(i):
        slug = f"another_{i}"
        owner = first if i % 2 == 0 else second
        with AgentsStore() as agents:
            agents.create(
                display_name=slug, slug=slug, provider="local", prompt="Help.", greeting="Hello"
            )
        item = proposals.create(
            "agent_update",
            "agent:" + slug,
            [{"path": "greeting", "before": "Hello", "after": "Welcome"}],
            {"greeting": "Update greeting."},
            "Update agent greeting",
            requested_by=owner.on_behalf_of,
            requested_via=owner.channel,
        )
        bound = {
            "id": item["id"],
            "hash": item["content_hash"],
            "version": item["version"],
            "action": "apply",
        }
        delivered(store, owner, bound, str(i))
        return owner, bound, str(i)

    def press(args):
        owner, bound, native = args
        return chat_approval.decide(
            owner, owner.external_id, action=bound["action"], native=native, proof=bound
        )

    cases = [new(i) for i in range(6)]
    four = [press(c) for c in cases[:4]]
    assert all(r and r["revision"] for r in four)
    with ThreadPoolExecutor(2) as pool:
        last = list(pool.map(press, cases[4:]))
    assert sum(bool(r) for r in last) == 1
    pending = cases[4 + last.index(None)]
    assert press(cases[0])["revision"] == four[0]["revision"]
    human, bound, _ = cases[0]
    undo = {**bound, "version": four[0]["revision"], "action": "undo"}
    delivered(store, human, undo, "undo")
    assert press((human, undo, "undo"))["revision"] > four[0]["revision"]
    assert press(pending) is None
    now[0] += 10
    assert press(pending)["revision"] > four[0]["revision"]


def test_known_proactive_delivery_advances_only_its_direct_conversation(
    draft, people, signed, monkeypatch
):
    from services import chat_subscriptions as reports

    _, p, proof = draft
    _, (_, other, _) = people
    handle = reports.subscribe(p.on_behalf_of.id, reports.ReportInput(link_id=p.link_id))["handle"]
    reports.send_now(p.on_behalf_of.id, handle)

    async def text(*args):
        return "Synthetic scheduled report."

    monkeypatch.setattr(reports, "_report_text", text)
    grant(other, proof)
    review_and_deliver(signed, p, proof, "31")
    review_and_deliver(signed, other, proof, "41")

    def post(op, **kwargs):
        return signed(
            "/internal/chat/deliveries", {"channel": "telegram", **source(), "op": op, **kwargs}
        ).json()

    lease = post("claim", handle=handle)
    assert post("attempt", receipt=lease["receipt"])["text"] == "Synthetic scheduled report."
    # A new card could arrive during native network I/O.
    review_and_deliver(signed, p, proof, "32")
    assert post("finish", receipt=lease["receipt"], outcome="sent") == {"state": "sent"}

    def implicit(who, native):
        return signed(
            "/internal/chat/proposal-decision",
            {**wire(who), "action": "apply", "native": native, "implicit": True, "proof": proof},
        ).json()

    assert "receipt" not in implicit(p, "32")
    assert implicit(other, "41")["card"]["kind"] == "change_applied"


def test_disabling_new_changes_preserves_only_original_approvers_undo(draft, people):
    from services import chat_approval_settings

    store, p, bound = draft
    _, (_, other, _) = people
    delivered(store, p, bound, "approval")
    result = chat_approval.decide(p, p.external_id, action="apply", native="approval", proof=bound)
    undo = {**bound, "action": "undo", "version": result["revision"]}
    delivered(store, p, undo, "undo")
    delivered(store, other, undo, "other")
    chat_approval_settings.configure(False, expected=1, actor=p.on_behalf_of)
    assert (
        chat_approval.decide(other, other.external_id, action="undo", native="other", proof=undo)
        is None
    )
    assert (
        chat_approval.decide(p, p.external_id, action="undo", native="undo", proof=undo)["revision"]
        > result["revision"]
    )


def test_an_older_ordinary_reply_delivered_after_the_review_interrupts_implicit_apply(
    draft, signed
):
    from services import bot_control

    _, p, proof = draft
    receipt = bot_control.issue_receipt(p, p.external_id)
    assert signed(
        "/internal/chat/message", {**wire(p), "kind": "check_delivery", "receipt": receipt}
    ).json()["accepted"]
    review_and_deliver(signed, p, proof, "fresh")
    assert signed(
        "/internal/chat/message",
        {**wire(p), "kind": "delivered", "receipt": receipt, "native_ref": "regular"},
    ).json()["accepted"]
    route = "/internal/chat/proposal-decision"
    request = {**wire(p), "action": "apply", "native": "fresh", "proof": proof}
    assert "receipt" not in signed(route, {**request, "implicit": True}).json()
    assert signed(route, request).json()["card"]["kind"] == "change_applied"


def test_definite_unwritten_apply_failure_releases_its_exact_card(draft, monkeypatch):
    from api import proposals as decisions
    from fastapi import HTTPException
    from services.revisions import RevisionStore

    store, p, bound = draft
    delivered(store, p, bound, "available")

    def press():
        return chat_approval.decide(
            p, p.external_id, action="apply", native="available", proof=bound
        )

    def refuse(*args):
        raise HTTPException(409, "unwritten")

    with monkeypatch.context() as m:
        m.setattr(decisions, "approve_proof", refuse)
        assert press() is None
    with RevisionStore()._connect() as db:
        assert db.execute("SELECT count(*) FROM chat_decision_outbox").fetchone()[0] == 0
    assert press()["revision"] > 0


def test_written_apply_reconciles_after_expired_proposal_rows_are_pruned(draft, monkeypatch):
    from services.revisions import RevisionStore

    store, p, bound = draft
    delivered(store, p, bound, "applied")
    with monkeypatch.context() as m:

        def interrupted(*args):
            raise OSError("synthetic interruption")

        m.setattr(chat_approval, "_record", interrupted)
        with pytest.raises(OSError):
            chat_approval.decide(p, p.external_id, action="apply", native="applied", proof=bound)
    journal = RevisionStore()
    with journal._connect() as db:
        db.execute("DELETE FROM proposals WHERE id=?", (bound["id"],))
    chat_approval.recover()
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_approval_results WHERE digest=?", (bound["hash"],)
            ).fetchone()[0]
            == 1
        )
    with journal._connect() as db:
        assert db.execute("SELECT count(*) FROM chat_decision_outbox").fetchone()[0] == 0


@pytest.mark.parametrize("access_change", ["role", "capability", "link"])
def test_changed_and_restored_authority_requires_new_review_and_delivery(
    draft, signed, access_change
):
    store, person, bound = draft
    review_and_deliver(signed, person, bound, "before")
    owner = person.on_behalf_of.id
    if access_change == "role":
        store.update(owner, role="viewer")
        store.update(owner, role="admin")
    elif access_change == "capability":
        store.update(owner, extra_capabilities=["outbound.call"])
        store.update(owner, extra_capabilities=[])
    else:
        chat_links.remove_link(person.link_id, owner=owner)
        assert chat_links.redeem(
            "telegram", person.external_id, chat_links.issue(owner, "telegram")["code"], **source()
        )
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM chat_review_grants WHERE link_id=?", (person.link_id,)
            ).fetchone()[0]
            == 0
        )
    answer = signed(
        "/internal/chat/message",
        {**wire(person), "text": "show proposal " + bound["id"], "want_receipt": True},
    ).json()
    # Ask AVA answers in words, but no card or proposal content is offered.
    assert "card" not in answer and "Desk" not in answer.get("text", "")
    assert (
        not signed(
            "/internal/chat/proposal-decision",
            {**wire(person), "action": "apply", "native": "before", "proof": bound},
        )
        .json()
        .get("receipt")
    )


def test_non_http_apply_failure_cleans_unwritten_intent_immediately(draft, monkeypatch):
    from api import proposals as decisions
    from services.revisions import RevisionStore

    store, person, bound = draft
    delivered(store, person, bound, "unchanged")

    def no_write(*args):
        raise RuntimeError("Synthetic local validation error")

    with monkeypatch.context() as local:
        local.setattr(decisions, "approve_proof", no_write)
        assert (
            chat_approval.decide(
                person, person.external_id, action="apply", native="unchanged", proof=bound
            )
            is None
        )
    with RevisionStore()._connect() as db:
        assert db.execute("SELECT count(*) FROM chat_decision_outbox").fetchone()[0] == 0
    assert (
        chat_approval.decide(
            person, person.external_id, action="apply", native="unchanged", proof=bound
        )["revision"]
        > 0
    )


def test_non_http_failure_after_durable_apply_returns_journal_revision(draft, monkeypatch):
    from api import proposals as decisions
    from services.revisions import RevisionStore

    store, person, bound = draft
    delivered(store, person, bound, "confirmed")
    real = decisions.approve_proof

    def written(*args):
        real(*args)
        raise RuntimeError("Synthetic interruption while returning receipt")

    monkeypatch.setattr(decisions, "approve_proof", written)
    result = chat_approval.decide(
        person, person.external_id, action="apply", native="confirmed", proof=bound
    )
    assert result and result["revision"] > 0
    with RevisionStore()._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM chat_decision_outbox").fetchone()[0] == 0
    with store.transaction() as db:
        assert db.execute("SELECT SUM(count) FROM chat_apply_usage").fetchone()[0] == 1


def test_owned_proposal_reference_that_matches_iban_keeps_review_disclosure(
    people, tmp_path, monkeypatch, request, signed
):
    """An actual generated proposal ID can incidentally pass an IBAN checksum."""
    from types import SimpleNamespace
    from assistant import proposals
    from services import chat_memory, chat_conversation
    identifier = 'ab08aaaaaaaa4aaaaaaaaaaaaaaaaaaa'
    assert chat_memory.contains_sensitive_text('show proposal ' + identifier)
    assert not chat_conversation.ordinary_operator_text('show proposal ' + identifier)
    monkeypatch.setattr(proposals, 'uuid4', lambda: SimpleNamespace(hex=identifier))
    bound_draft = request.getfixturevalue('draft')
    assert bound_draft[2]['id'] == identifier
    test_each_review_and_result_carries_disclosure_and_owner_undo_window(bound_draft, signed)


@pytest.fixture
def checksum_draft(people, tmp_path, monkeypatch, request):
    from types import SimpleNamespace
    from assistant import proposals
    monkeypatch.setattr(proposals, 'uuid4', lambda: SimpleNamespace(hex='ab08aaaaaaaa4aaaaaaaaaaaaaaaaaaa'))
    return request.getfixturevalue('draft')


@pytest.mark.parametrize('case', ['owned', 'wrong_owner', 'grant_expired', 'revoked', 'stale_version',
                                  'stale_hash', 'stale_generation', 'wrong_scope', 'proposal_expired',
                                  'superseded', 'deleted', 'unrelated_prose', 'surrounding_secret', 'link_revoked', 'account_stale'])
def test_checksum_reference_eligibility_is_current_exact_and_canonical(checksum_draft, people, monkeypatch, signed, case):
    from types import SimpleNamespace
    from services import chat_conversation, chat_memory
    from services.revisions import RevisionStore
    store, person, proof = checksum_draft
    text = 'show proposal ' + proof['id']
    if case == 'wrong_owner':person = people[1][1]
    elif case == 'link_revoked':
        with store.transaction() as db:db.execute('DELETE FROM chat_links WHERE id=?', (person.link_id,))
    elif case == 'account_stale':
        with store.transaction() as db:db.execute('UPDATE accounts SET token_version=token_version+1 WHERE id=?', (person.on_behalf_of.id,))
    elif case in {'grant_expired', 'revoked', 'stale_version', 'stale_hash', 'stale_generation', 'wrong_scope'}:
        sql = {'grant_expired': 'UPDATE chat_review_grants SET expires=0',
               'revoked': 'DELETE FROM chat_review_grants',
               'stale_version': 'UPDATE chat_review_grants SET version=version+1',
               'stale_hash': "UPDATE chat_review_grants SET digest='invalid'",
               'stale_generation': 'UPDATE chat_review_grants SET generation=generation+1',
               'wrong_scope': "UPDATE chat_review_grants SET scope='other'"}[case]
        with store.transaction() as db:db.execute(sql)
    elif case in {'proposal_expired', 'superseded', 'deleted'}:
        sql = {'proposal_expired': "UPDATE proposals SET expires_at='2001-01-01T00:00:00Z'",
               'superseded': "UPDATE proposals SET state='superseded'",
               'deleted': 'DELETE FROM proposals'}[case]
        with RevisionStore()._connect() as db:db.execute(sql)
    elif case == 'unrelated_prose':text = 'My bank identifier is ' + proof['id']
    elif case == 'surrounding_secret':text += ' password=synthetic-private-secret'
    original_current = chat_memory.is_current
    monkeypatch.setattr(chat_memory, 'is_current', lambda *args: False)
    conversation = chat_conversation.Conversation(person, person.external_id, SimpleNamespace(epoch=0, turns=[]))
    assert chat_memory.contains_sensitive_text(text)
    before = store._connect().execute('SELECT count(*) FROM chat_review_grants').fetchone()[0]
    assert conversation.operator_messages(text) == ((text,) if case == 'owned' else ())
    assert store._connect().execute('SELECT count(*) FROM chat_review_grants').fetchone()[0] == before
    monkeypatch.setattr(chat_memory, 'is_current', original_current)
    if case != 'owned':
        response = signed('/internal/chat/message', {**wire(person), 'text': text, 'want_receipt': True}).json()
        assert 'card' not in response and 'Welcome' not in str(response) and 'Desk' not in str(response)


def test_checksum_reference_quote_grounding_requires_fresh_current_conversation(checksum_draft, monkeypatch):
    from types import SimpleNamespace
    from assistant.draft_grounding import verified_quotes
    from services import chat_conversation, chat_memory
    store, person, proof = checksum_draft
    text = 'show proposal ' + proof['id']
    args = {'name': 'proposal.apply', 'inputs': {'id': proof['id']},
            'operator_quotes': {'name': text, 'inputs.id': proof['id']}}
    monkeypatch.setattr(chat_memory, 'is_current', lambda *args: True)
    conversation = chat_conversation.Conversation(person, person.external_id, SimpleNamespace(epoch=0, turns=[]))
    assert verified_quotes('request_action', args, (text,), directory=[]) is None
    assert verified_quotes('request_action', args, (text,), directory=[], conversation=conversation) is not None
    # A caller cannot smuggle a private history item alongside a granted current reference.
    secret = 'password=synthetic-private-secret'
    conversation.state.turns = [{'question': secret, 'refs': []}]
    assert verified_quotes('request_action', args, (secret, text), directory=[], conversation=conversation) is None
    monkeypatch.setattr(chat_memory, 'is_current', lambda *args: False)
    assert verified_quotes('request_action', args, (text,), directory=[], conversation=conversation) is None
    monkeypatch.setattr(chat_memory, 'is_current', lambda *args: True)
    # Fresh resolution is mandatory even after a successful eligibility/quote check.
    with store.transaction() as db:db.execute('DELETE FROM chat_review_grants')
    assert verified_quotes('request_action', args, (text,), directory=[], conversation=conversation) is None

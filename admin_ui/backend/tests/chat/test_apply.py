"""An application decision must originate in an exact card delivered to this account."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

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
                lambda _: consume(store, p, room, action="apply", native=None, proof=None), range(2)
            )
        )
    assert results.count(ref()) == 1 and results.count(None) == 1


def test_revocation_after_delivery_stales_the_exact_card(people):
    store, (p, _, __) = people
    card(store, p, p.external_id)
    with store.transaction() as db:
        db.execute("UPDATE accounts SET disabled=1 WHERE id=?", (p.on_behalf_of.id,))
    assert consume(store, p, p.external_id, action="apply", native="101", proof=ref()) is None

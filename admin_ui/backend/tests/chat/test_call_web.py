"""A web approval must recover the original live chat authority."""

from .test_call_native_controls import call_card
from .test_apply import people
from services import chat_approval, chat_links


def test_web_draft_origin_requires_original_current_link_and_owner(people):
    from services import chat_call_web as web
    from services import chat_authority

    store, (person, other, _) = people
    store.update(person.on_behalf_of.id, extra_capabilities=["outbound.call"])
    person = chat_authority.resolve(
        person.channel,
        person.external_id,
        generation=person.generation,
        installation_binding=person.installation_binding,
    )
    room = person.external_id
    job = {
        "job_id": "f" * 32,
        "binding": chat_approval._scope(person, room),
        "account_id": person.on_behalf_of.id,
    }
    from services import chat_action_settings

    chat_action_settings.configure_action("call.place", True, expected=1, actor=person.on_behalf_of)
    web.remember(person, room, job)
    with store.transaction() as db:
        assert web.origin(person.on_behalf_of, job, db) == (person, room)
        assert not web.origin(other.on_behalf_of, job, db)
        db.execute("DELETE FROM chat_links WHERE id=?", (person.link_id,))
        assert not web.origin(person.on_behalf_of, job, db)


def test_native_and_web_approval_share_one_claim(call_card, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from threading import Barrier
    from services import chat_actions, chat_action_dispatch, chat_call_web

    store, owner, _, job, _, _, proof = call_card
    chat_call_web.remember(owner, owner.external_id, job)
    entry = chat_actions.ACTIONS["call.place"]
    sends = []
    monkeypatch.setitem(
        chat_actions.ACTIONS,
        entry.name,
        replace(entry, execute=lambda *_: sends.append("dispatch") or "Approval recorded."),
    )
    barrier = Barrier(2)

    def web():
        barrier.wait()
        return chat_call_web.approve(owner.on_behalf_of, job["job_id"], job["version"], job["content_hash"])

    def native():
        barrier.wait()
        return chat_action_dispatch.decide(
            owner, owner.external_id, action="confirm", native="call-native", proof=proof
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(web), pool.submit(native)]
        for future in futures:
            assert future.result(timeout=5)
    assert sends == ["dispatch"]
    with store.transaction() as db:
        assert chat_action_dispatch.usage_in(db, "call.place") == 1

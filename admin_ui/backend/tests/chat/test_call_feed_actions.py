"""Proactive call actions recheck the signed recipient and native disclosure receipt."""

from unittest.mock import AsyncMock, Mock

import pytest

from .installations import source
from .test_apply import signed
from .test_call_feed_settings import link, site


def stage(signer, command, *, peer="1234", group=None):
    return signer("/internal/chat/message", payload(command, peer=peer, group=group))


def payload(text, *, peer="1234", group=None):
    return {
        **source(),
        "channel": "telegram",
        "external_id": peer,
        "conversation_id": group or peer,
        "is_group": bool(group),
        "group_id": group,
        "text": text,
        "want_receipt": True,
    }


@pytest.mark.asyncio
async def test_feed_reference_cannot_follow_a_different_link(site):
    from services import call_feed_actions

    store, admin, viewer = site
    actor = link(admin, "telegram", "1234")
    other = link(viewer, "telegram", "5678")
    with store.transaction() as db:
        call_feed_actions.migrate(db)
        handle = call_feed_actions.bind_reference(db, actor, "fixture-call", 200)
    assert call_feed_actions.resolve(actor, handle, stamp=201).record_id == "fixture-call"
    assert call_feed_actions.resolve(other, handle, stamp=201) is None


@pytest.mark.asyncio
async def test_transcript_requires_acknowledged_disclosure_and_pages_remain_private(site, monkeypatch):
    from api import chat_gateway
    from services import call_feed_actions

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    with store.transaction() as db:
        call_feed_actions.migrate(db)
        ref = call_feed_actions.bind_reference(db, actor, "fixture-call", call_feed_actions.now())
    page = Mock(return_value={"text": "Private fixture transcript", "next_offset": 19})
    summary = AsyncMock(return_value={"text": "Private fixture summary"})
    monkeypatch.setattr(call_feed_actions, "_content", lambda: type(
        "Content", (), {"transcript_page": page, "summary": summary}
    ))
    offered = await chat_gateway.handle_message(payload("/call transcript " + ref))
    assert offered["kind"] == "card"
    assert "Telegram" in repr(offered["card"]["fields"])
    assert "Private fixture" not in repr(offered)
    share = offered["card"]["buttons"][0]["item_id"]
    assert "Private fixture" not in repr(await chat_gateway.handle_message(payload("/call share " + share)))
    page.assert_not_called()
    delivery = {key: value for key, value in payload("").items() if key not in {"text", "want_receipt"}}
    for kind in ("check_delivery", "delivered"):
        assert await chat_gateway.handle_message({
            **delivery, "kind": kind, "receipt": offered["receipt"],
        }) == {"accepted": True}
    result = await chat_gateway.handle_message(payload("/call share " + share))
    assert "Private fixture summary" in result["text"]
    assert "Private fixture transcript" in result["text"]
    assert "/call transcript " + ref + " 19" in result["text"]
    assert result["receipt"]
    group = await chat_gateway.handle_message(payload("/call transcript " + ref, group="-200"))
    assert "Private fixture" not in repr(group)


def test_real_signed_private_reply_refuses_access_change_before_native_send(site, signed, monkeypatch):
    from services import call_feed_actions, chat_links

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    chat_links.allow_group("telegram", "-200", owner=admin.id)
    with store.transaction() as db:
        ref = call_feed_actions.bind_reference(db, actor, "fixture-call", call_feed_actions.now())
    response = stage(signed, "/call transcript " + ref, group="-200")
    assert response.status_code == 200
    assert "direct chat" in response.json()["text"]
    notice = stage(signed, "/call listen " + ref).json()
    assert notice["card"]["kind"] == "feed_disclosure"
    assert notice["receipt"]
    store.create("other-feed-admin", "synthetic-password", "admin", ())
    store.update(admin.id, role="viewer")
    check = {key: value for key, value in payload("").items() if key not in {"text", "want_receipt"}}
    check.update(kind="check_delivery", receipt=notice["receipt"])
    assert signed("/internal/chat/message", check).json() == {"accepted": False}
    assert "no longer available" in stage(signed, "/call listen " + ref).json()["text"]


def test_signed_note_submission_uses_one_grant_and_never_logs_text(site, signed, monkeypatch):
    from services import assistant_actions, call_feed_actions, call_notes

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    assistant_actions.set_capture(True, expected=False, actor=admin.id)
    with store.transaction() as db:
        ref = call_feed_actions.bind_reference(db, actor, "fixture-call", call_feed_actions.now())
    save = Mock(return_value={"saved": True})
    monkeypatch.setattr(call_notes, "add_chat_note", save)
    prompt = stage(signed, "/call note " + ref).json()
    form = prompt["text"].split()[3]
    private_text = "Synthetic private notes  keep internal spacing\nand line breaks"
    saved = stage(signed, f" call  save\t{form}   call-back\t{private_text} ").json()
    assert saved["text"].startswith("Saved in Call History.")
    assert save.call_args.args == (actor, "fixture-call", private_text)
    assert save.call_args.kwargs == {"kind": "call_back", "request_id": form}
    with store.transaction() as db:
        assert not db.execute("SELECT 1 FROM assistant_actions WHERE message_text LIKE '%Synthetic private%'").fetchone()

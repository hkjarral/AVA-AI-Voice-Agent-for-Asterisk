"""Groups: being added is the permission, and unlinked members are group guests with the audience ceiling."""
from contextlib import closing
from unittest.mock import AsyncMock

import pytest

from services import bot_control, chat_authority, chat_links
from services.accounts import AccountStore

from .installations import activate, source


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    operator = store.create("frontdesk", "fixture-password", "admin", ())
    assert chat_links.redeem("telegram", "desk", chat_links.issue(operator.id, "telegram")["code"], **source())
    return store, operator


def joined(group="team", added_by="desk", title="Front desk"):
    row = bot_control.public()
    return bot_control.control({"op": "group_joined", "api_version": 2, "install_id": row["install_id"],
                                "channel": "telegram", "group_id": group, "title": title,
                                "added_by_external_id": added_by, **source()})


def left(group="team"):
    return bot_control.control({"op": "group_left", "channel": "telegram", "group_id": group, **source()})


def message(text, sender="stranger", group="team", **extra):
    return {**source(), "channel": "telegram", "external_id": sender, "conversation_id": group,
            "group_id": group, "is_group": True, "text": text, **extra}


def rows(store, sql, args=()):
    with closing(store._connect()) as db:
        return [tuple(r) for r in db.execute(sql, args)]


def test_linked_adder_activates_counts_once_and_unlinked_adder_leaves_one_pending_reply(site, monkeypatch):
    store, operator = site
    history = []
    original = chat_links.enqueue
    monkeypatch.setattr(chat_links, "enqueue", lambda db, **kw: (history.append(kw), original(db, **kw)))
    first = joined()
    assert first["state"] == "active" and first["reply"].startswith("Hello")
    # Telegram can report one join twice; the second changes nothing and greets nobody.
    chat_links.change_group("telegram", "team", audience="call_content")
    assert joined() == {"state": "active", "reply": None}
    [row] = chat_links.groups()
    assert row["audience"] == "call_content" and row["state"] == "active" and row["added_by_name"] == "frontdesk"
    assert set(row) == {"channel", "group_id", "title", "audience", "state", "reply_mode", "added_by_name",
                        "installation_epoch"}
    assert [h["summary"] for h in history] == ["Group activated"] and history[0]["actor"] == operator.id
    assert "team" not in repr(history) and "Front desk" not in repr(history)
    assert joined("other", added_by="stranger") == {"state": "pending", "reply": chat_links.PENDING_REPLY}
    assert joined("other", added_by=None) == {"state": "pending", "reply": None}
    assert {g["group_id"]: g["state"] for g in chat_links.groups()} == {"team": "active", "other": "pending"}
    assert left("other") == {"state": "removed", "reply": None}
    assert left("never-joined")["state"] == "removed"
    assert [g["group_id"] for g in chat_links.groups()] == ["team"]


def test_group_events_from_another_installation_are_refused(site):
    with pytest.raises(bot_control.Stale):
        bot_control.control({"op": "group_joined", "channel": "telegram", "group_id": "team", "title": None,
                             "added_by_external_id": "desk", "generation": source()["generation"],
                             "installation_binding": "0" * 32})
    with pytest.raises(ValueError):
        bot_control.control({"op": "group_joined", "channel": "telegram", "group_id": "team", "title": "a\nb",
                             "added_by_external_id": "desk", **source()})


@pytest.mark.asyncio
async def test_unlinked_member_in_active_group_gets_counts_only_and_no_memory(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant import dispatcher
    store, _ = site
    joined()
    guest = chat_authority.resolve("telegram", "stranger", "team", guest=True, **source())
    assert guest.kind == "group_guest" and guest.on_behalf_of is None
    assert guest.capabilities == {"calls.read", "config.read"} and not guest.has("calls.content")
    assert chat_authority.resolve("telegram", "stranger", "team", **source()) is None
    seen = []

    async def aggregate(principal, tool, args):
        seen.append((principal.kind, tool))
        return {"total": 4}

    monkeypatch.setattr(dispatcher, "call_tool", aggregate)
    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("unexpected model call")))
    answer = await gateway.handle_message(message("How many calls today?", want_receipt=True))
    assert answer["text"] == "4 calls today." and answer["receipt"]
    assert seen == [("group_guest", "call_stats")]
    check = {**message("x"), "kind": "check_delivery", "receipt": answer["receipt"]}
    check.pop("text")
    assert (await gateway.handle_message(check))["accepted"]
    assert (await gateway.handle_message({**check, "kind": "delivered"}))["accepted"]
    assert rows(store, "SELECT count(*) FROM chat_memory_turns") == [(0,)]
    assert rows(store, "SELECT count(*) FROM chat_memory_rooms") == [(0,)]
    activity = rows(store, "SELECT account_id,message_text FROM assistant_actions ORDER BY id DESC LIMIT 1")
    assert activity == [(None, None)]
    # Notes, feed and approval commands get no account-scoped handling in a group.
    monkeypatch.setattr(gateway, "ask", AsyncMock(return_value=type("A", (), {"text": "ok", "model": "m"})()))
    await gateway.handle_message(message("remember that the gate code is 1234", want_receipt=True))
    assert rows(store, "SELECT count(*) FROM chat_memory_notes") == [(0,)]
    assert rows(store, "SELECT count(*) FROM chat_memory_turns") == [(0,)]


@pytest.mark.asyncio
async def test_guest_audience_follows_the_group_and_revocation_is_immediate(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant.runtime import Answer
    joined()
    chat_links.change_group("telegram", "team", audience="call_content")
    guest = chat_authority.resolve("telegram", "stranger", "team", guest=True, **source())
    assert guest.capabilities == {"calls.read", "calls.content"}
    chat_links.change_group("telegram", "team", audience="counts")
    assert not chat_authority.current(guest)

    async def answer(principal, question):
        assert principal.on_behalf_of is None
        chat_links.remove_group("telegram", "team")
        return Answer(text="private in-flight answer")

    monkeypatch.setattr(gateway, "ask", answer)
    assert await gateway.handle_message(message("who called", want_receipt=True)) == gateway.SILENT


@pytest.mark.asyncio
async def test_linked_member_keeps_own_grants_capped_by_audience_not_the_inviter(site):
    store, operator = site
    viewer = store.create("observer", "fixture-password", "viewer", ())
    assert chat_links.redeem("telegram", "observer", chat_links.issue(viewer.id, "telegram")["code"], **source())
    joined()
    chat_links.change_group("telegram", "team", audience="call_content")
    member = chat_authority.resolve("telegram", "observer", "team", guest=True, **source())
    assert member.kind == "service" and member.on_behalf_of.id == viewer.id
    assert member.capabilities <= {"calls.read", "calls.content"} and not member.has("calls.content")


@pytest.mark.asyncio
async def test_pause_pending_and_unknown_groups_are_quiet_and_direct_chats_still_refuse(site, monkeypatch):
    from api import chat_gateway as gateway
    tool = AsyncMock(return_value={"total": 1})
    monkeypatch.setattr(gateway.dispatcher, "call_tool", tool)
    joined()
    joined("other", added_by="stranger")
    assert await gateway.handle_message(message("How many calls today?", group="other")) == gateway.SILENT
    assert await gateway.handle_message(message("How many calls today?", group="unknown")) == gateway.SILENT
    chat_links.set_paused(True, actor="fixture")
    for sender in ("stranger", "desk"):
        assert await gateway.handle_message(message("How many calls today?", sender=sender)) == gateway.SILENT
    assert joined("third", added_by="desk")["reply"] is None
    tool.assert_not_awaited()
    direct = {**source(), "channel": "telegram", "external_id": "unknown", "conversation_id": "unknown",
              "is_group": False, "text": "hello"}
    assert (await gateway.handle_message(direct))["text"] == gateway.UNLINKED
    chat_links.set_paused(False, actor="fixture")
    assert (await gateway.handle_message(message("How many calls today?")))["text"] == "1 call today."


@pytest.mark.asyncio
async def test_mention_only_group_answers_only_when_addressed(site, monkeypatch):
    from api import chat_gateway as gateway
    monkeypatch.setattr(gateway.dispatcher, "call_tool", AsyncMock(return_value={"total": 2}))
    joined()
    chat_links.change_group("telegram", "team", reply_mode="addressed")
    assert await gateway.handle_message(message("How many calls today?")) == gateway.SILENT
    assert (await gateway.handle_message(message("AVA how many calls today")))["kind"] == "text"


def test_group_quota_is_shared_by_guests_and_linked_members(site, monkeypatch):
    _, operator = site
    monkeypatch.setattr(chat_authority, "PER_GROUP", 2)
    key = chat_authority.group_key("telegram", "team")
    assert "team" not in key
    assert chat_authority.admit(None, "telegram", key)
    assert chat_authority.admit(operator.id, "telegram", key)
    assert not chat_authority.admit(None, "telegram", key)
    assert not chat_authority.admit(operator.id, "telegram", key)
    assert chat_authority.admit(operator.id, "telegram")


def test_other_resolvers_never_see_a_guest(site):
    joined()
    with closing(chat_links._store()._connect()) as db:
        row = chat_links.active(db, "telegram")
        assert chat_authority._resolve(db, chat_links._store(), "telegram", "stranger", "team",
                                       row["generation"], row["binding"]) is None


def test_rejoin_after_a_lost_leave_needs_a_linked_adder_to_stay_active(site):
    joined()
    chat_links.change_group("telegram", "team", audience="call_content")
    # The leave report was lost; a linked person re-adding AVA changes nothing.
    assert joined() == {"state": "active", "reply": None}
    assert chat_links.groups()[0]["audience"] == "call_content"
    # An unlinked or unknown adder demotes it once; the admin's audience is kept for re-allowing.
    assert joined(added_by="stranger") == {"state": "pending", "reply": chat_links.PENDING_REPLY}
    assert joined(added_by=None) == {"state": "pending", "reply": None}
    [row] = chat_links.groups()
    assert row["state"] == "pending" and row["audience"] == "call_content"
    assert chat_authority.resolve("telegram", "stranger", "team", guest=True, **source()) is None


def test_membership_sync_removes_groups_the_bot_has_left(site):
    for group in ("team", "other", "third"):
        joined(group)
    joined("pending", added_by="stranger")
    sync = {"op": "membership_sync", "channel": "telegram", "groups": ["other"], **source()}
    assert bot_control.control(sync) == {"removed": 3}
    assert [g["group_id"] for g in chat_links.groups()] == ["other"]
    with pytest.raises(bot_control.Stale):
        bot_control.control({**sync, "installation_binding": "0" * 32})

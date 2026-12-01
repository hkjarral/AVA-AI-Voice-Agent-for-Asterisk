"""Live call cards (ringing, answered, outcome in one message) and per-person card fields."""
from datetime import datetime, timezone
import json

import pytest

from services import chat_call_feed, chat_links, chat_live_calls, chat_subscriptions
from src.core.call_history import CallHistoryStore, CallRecord

from .installations import source
from .test_call_feed_settings import site, link  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fresh_moments():
    chat_live_calls.reset()
    yield
    chat_live_calls.reset()


def _lane(channel, op, **data):
    return chat_live_calls.exchange({"channel": channel, **source(channel), "op": op, **data})


def _ringing(call="chan-1", **extra):
    return {"call": call, "phase": "ringing", "caller_name": "Pat Example", "caller_number": "555-0101",
            "called_number": "555-0199", **extra}


def _history(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    return CallHistoryStore(str(path))


async def _final(owner, store, call_id="chan-1:conversation-1"):
    end = datetime.fromtimestamp(chat_call_feed.settings(owner).started_at + 1, timezone.utc)
    assert await store.save(CallRecord(call_id=call_id, caller_name="Pat Example", caller_number="555-0101",
                                       context_name="front-desk", start_time=end, end_time=end))
    payload = {"channel": owner.channel, **source(owner.channel)}
    claim = await chat_subscriptions.exchange({**payload, "op": "claim", "handle": owner.link_id})
    attempted = await chat_subscriptions.exchange({**payload, "op": "attempt", "receipt": claim["receipt"]})
    await chat_subscriptions.exchange({**payload, "op": "finish", "receipt": claim["receipt"], "outcome": "sent"})
    return attempted


def test_defaults_are_on_for_every_call_people_and_keep_todays_fields(site):
    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    prefs = chat_call_feed.settings(owner)
    assert prefs.announce_answered is True and prefs.separate_live_messages is False
    assert "called_number" not in prefs.card_fields and "summary" in prefs.card_fields
    [row] = chat_links.list_links(admin.id)
    assert row["feed"]["announce_answered"] is True
    assert row["feed"]["card_fields"] == list(chat_call_feed.DEFAULT_CARD_FIELDS)


def test_options_change_without_a_level_and_reject_unknown_fields(site):
    _, admin, viewer = site
    owner = link(admin, "telegram", "1234")
    saved = chat_call_feed.set_level(owner, announce_answered=False, card_fields=["outcome", "time"])
    assert saved["level"] == "every_call" and saved["announce_answered"] is False
    assert saved["card_fields"] == ["time", "outcome"]  # Always stored in card order.
    with pytest.raises(ValueError):
        chat_call_feed.set_level(owner, card_fields=["caller_ssn"])
    with pytest.raises(chat_call_feed.Unavailable):  # Options alone never start a viewer's feed.
        chat_call_feed.set_level(link(viewer, "telegram", "5678"), announce_answered=True)


@pytest.mark.asyncio
async def test_ringing_then_answered_edit_one_message_and_the_final_card_replaces_it(site, tmp_path, monkeypatch):
    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    store = _history(tmp_path, monkeypatch)
    chat_call_feed.set_level(owner, card_fields=[*chat_call_feed.DEFAULT_CARD_FIELDS, "called_number"])
    assert chat_live_calls.record([_ringing()]) == 1
    [ringing] = _lane("telegram", "list")["items"]
    assert ringing["text"] == "📞 Ringing · Pat Example · 555-0101 → 555-0199"
    assert ringing["destination"] == "1234" and "replace" not in ringing
    assert _lane("telegram", "list") == {"items": []}  # One attempt per phase.
    assert _lane("telegram", "sent", item=ringing["item"], conversation="1234", id="77") == {"state": "sent"}

    chat_live_calls.record([{"call": "chan-1", "phase": "answered", "agent": "front-desk",
                             "started_at": "2026-11-29T14:05:00+00:00"}])
    [answered] = _lane("telegram", "list")["items"]
    assert answered["replace"] == {"conversation": "1234", "id": "77"}
    assert answered["text"].startswith("📞 ") and answered["text"].endswith(
        "Pat Example · 555-0101 → front-desk · AVA answering")
    chat_live_calls.record([{"call": "chan-1", "phase": "ringing"}])  # Never moves backwards.
    _lane("telegram", "sent", item=answered["item"], conversation="1234", id="77")

    attempted = await _final(owner, store)
    assert attempted["replace"] == {"conversation": "1234", "id": "77"}
    assert "_call_key" not in attempted["card"]
    chat_live_calls.record([{"call": "chan-1", "phase": "ended", "answered": True}])
    assert _lane("telegram", "list") == {"items": []}


@pytest.mark.asyncio
async def test_whatsapp_gets_the_final_card_only_unless_the_person_chose_separate_messages(site, tmp_path, monkeypatch):
    _, admin, _ = site
    owner = link(admin, "whatsapp", "15550100")
    store = chat_links._store()
    with store.transaction() as db:
        db.execute("UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'",
                   (json.dumps({"mode": "WHATSAPP-BAILEYS"}),))
    chat_live_calls.record([_ringing()])
    assert _lane("whatsapp", "list") == {"items": []}
    chat_call_feed.set_level(owner, separate_live_messages=True)
    [ringing] = _lane("whatsapp", "list")["items"]
    _lane("whatsapp", "sent", item=ringing["item"], conversation="15550100@s.whatsapp.net", id="wa-1")
    chat_live_calls.record([{"call": "chan-1", "phase": "answered"}])
    [answered] = _lane("whatsapp", "list")["items"]
    assert "replace" not in answered  # A separate message; WhatsApp cannot edit.
    attempted = await _final(owner, _history(tmp_path, monkeypatch))
    assert "replace" not in attempted


def test_switch_off_level_and_quiet_hours_stop_live_cards(site, monkeypatch):
    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    chat_live_calls.record([_ringing()])
    chat_call_feed.set_level(owner, announce_answered=False)
    assert _lane("telegram", "list") == {"items": []}
    chat_call_feed.set_level(owner, "missed_failed", announce_answered=True)
    assert _lane("telegram", "list") == {"items": []}
    chat_call_feed.set_level(owner, "every_call")
    assert len(_lane("telegram", "list")["items"]) == 1


def test_viewer_without_content_never_sees_caller_identity(site):
    _, _, viewer = site
    staff = link(viewer, "telegram", "5678")
    assert not staff.has("calls.content")
    call = {**_ringing(), "agent": "front-desk"}
    for phase in ("ringing", "answered", "not_answered", "ended"):
        text = chat_live_calls.line(call, staff, chat_call_feed.CARD_FIELDS, phase, "UTC")
        assert "555-01" not in text and "Pat" not in text and "A caller" in text


def test_chosen_fields_shape_the_line_and_the_per_chat_limit_holds(site):
    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    chat_call_feed.set_level(owner, card_fields=["caller_number", "outcome"])
    chat_live_calls.record([_ringing(f"chan-{n}") for n in range(5)])
    items = _lane("telegram", "list")["items"]
    assert len(items) == chat_live_calls.LIVE_PER_LINK
    assert items[0]["text"] == "📞 Ringing · 555-0101"


def test_a_call_that_never_reached_ava_ends_in_place(site):
    _, admin, _ = site
    link(admin, "telegram", "1234")
    chat_live_calls.record([_ringing()])
    [item] = _lane("telegram", "list")["items"]
    assert item["text"] == "📞 Ringing · Pat Example · 555-0101"  # Called number is off by default.
    _lane("telegram", "sent", item=item["item"], conversation="1234", id="9")
    chat_live_calls.record([{"call": "chan-1", "phase": "ended", "answered": False}])
    [ended] = _lane("telegram", "list")["items"]
    assert ended["replace"] == {"conversation": "1234", "id": "9"}
    assert ended["text"].endswith("· Ended before AVA answered")


def test_reports_are_scoped_to_the_installation_and_expire(site):
    _, admin, _ = site
    link(admin, "telegram", "1234")
    chat_live_calls.record([_ringing()])
    [item] = _lane("telegram", "list")["items"]
    with pytest.raises(chat_live_calls.Conflict):
        chat_live_calls.exchange({"channel": "telegram", "generation": source()["generation"],
                                  "installation_binding": "0" * 32, "op": "list"})
    with pytest.raises(chat_live_calls.Conflict):
        _lane("telegram", "sent", item="f" * 32, conversation="1234", id="9")
    assert _lane("telegram", "sent", item=item["item"], conversation="1234", id="9") == {"state": "sent"}
    with pytest.raises(chat_live_calls.Conflict):  # A token is used once.
        _lane("telegram", "sent", item=item["item"], conversation="1234", id="9")


def test_moments_ignore_malformed_input():
    assert chat_live_calls.record("nope") == 0
    assert chat_live_calls.record([{"call": "", "phase": "ringing"}, {"call": "x", "phase": "dialing"}, 7]) == 0
    assert chat_live_calls.record([{"call": "chan-9:conv", "phase": "answered"}]) == 1
    assert "chan-9" in chat_live_calls._calls


def _card(fields, viewer=None):
    from services import call_cards
    from .test_call_cards import actor, row

    record = row(called_number="555-0199", transfer_destination="Sales desk", outcome="transferred")
    card = call_cards.build_card(record, viewer or actor(), zone="UTC", summary="Asked about hours.", fields=fields)
    return dict(card["fields"])


def test_card_renders_only_chosen_fields_and_defaults_match_today():
    from .test_call_cards import actor

    everything = _card(None)
    assert set(everything) == {"Call", "Time", "Caller", "Agent", "Duration", "Recorded outcome", "AI summary"}
    assert "Sales desk" in everything["Recorded outcome"]
    assert _card(["caller_number", "called_number"]) == {
        "Call": "Call finished", "Caller": "*+1 555 010 0200*", "Called number": "555-0199"}
    trimmed = _card(["outcome"])
    assert set(trimmed) == {"Call", "Recorded outcome"} and "Sales desk" not in trimmed["Recorded outcome"]
    assert _card(["transfer_destination"])["Transferred to"] == "Sales desk"
    counts = _card(chat_call_feed.CARD_FIELDS, actor("counts"))
    assert counts == {"Calls": "1 call"}  # The audience ceiling still applies.
    no_content = _card(chat_call_feed.CARD_FIELDS, actor(caps=frozenset({"calls.read"})))
    assert not {"Caller", "Called number", "AI summary", "Transferred to"} & set(no_content)


@pytest.mark.asyncio
async def test_feed_card_and_list_rows_follow_the_same_choice(site, tmp_path, monkeypatch):
    import re

    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    chat_call_feed.set_level(owner, card_fields=["agent", "outcome"])
    store = _history(tmp_path, monkeypatch)
    attempted = await _final(owner, store, "solo:1")
    assert [label for label, _ in attempted["card"]["fields"]][:3] == ["Call", "Agent", "Recorded outcome"]
    assert not any(button["action"] == "call_listen" for button in attempted["card"]["buttons"])
    assert "Pat" not in str(attempted["card"])

    from services import chat_feed_pacing
    with chat_links._store().transaction() as db:
        row = db.execute("SELECT * FROM chat_subscriptions WHERE handle=?", (owner.link_id,)).fetchone()
        prefs = chat_call_feed._settings_in(db, chat_links._store(), owner)
        [record] = db.execute("SELECT record_id FROM chat_feed_batch_items").fetchall()
        batch = chat_feed_pacing.create(db, row, owner, prefs, [(1, record[0])], 10**10 - 10, "UTC")
        db.execute("UPDATE chat_feed_batches SET visible=1 WHERE batch=?", (batch,))
    page = chat_call_feed.list_batch(owner, batch)["text"]
    assert re.search(r"1\. front-desk · Handled · /call open [0-9a-f]{32}", page)
    assert "Pat" not in page and "555-01" not in page


def test_caller_details_leave_memory_after_the_call(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(chat_live_calls, "_now", lambda: clock[0])
    chat_live_calls.record([_ringing(), _ringing("chan-2")])
    chat_live_calls.record([{"call": "chan-1", "phase": "ended"}])
    clock[0] += chat_live_calls.ENDED_KEEP + 1
    chat_live_calls.record([])
    chat_live_calls.record([{"call": "chan-3", "phase": "ringing"}])
    assert set(chat_live_calls._calls) == {"chan-2", "chan-3"}
    clock[0] += chat_live_calls.CALL_TTL + 1
    chat_live_calls.record([{"call": "chan-4", "phase": "ringing"}])
    assert set(chat_live_calls._calls) == {"chan-4"}


def test_nothing_live_skips_the_recipient_query(site, monkeypatch):
    _, admin, _ = site
    link(admin, "telegram", "1234")
    called = []
    real = chat_live_calls._recipients
    monkeypatch.setattr(chat_live_calls, "_recipients", lambda *a: called.append(1) or real(*a))
    assert _lane("telegram", "list") == {"items": []}
    assert called == []
    chat_live_calls.record([_ringing()])
    assert len(_lane("telegram", "list")["items"]) == 1 and called == [1]

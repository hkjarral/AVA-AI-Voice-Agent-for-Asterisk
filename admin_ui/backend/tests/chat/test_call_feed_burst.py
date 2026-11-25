"""Exercise the same list/claim/attempt/finish protocol used by the signed delivery route."""

import hashlib
import re
from datetime import datetime, timezone

import pytest

from services import chat_call_feed, chat_links, chat_subscriptions
from src.core.call_history import CallHistoryStore, CallRecord

from .installations import source
from .test_apply import signed
from .test_call_feed_settings import link, site


@pytest.fixture
def feed(site, tmp_path, monkeypatch):
    store, admin, _ = site
    first = link(admin, "telegram", "3101")
    other = store.create("second-admin", "generated-test-password", "admin", [])
    second = link(other, "telegram", "3102")
    start = int(max(chat_call_feed.settings(a).started_at for a in (first, second))) + 1
    monkeypatch.setenv("TZ", "UTC")
    digest_at = datetime.fromtimestamp(start - 60, timezone.utc).strftime("%H:%M")
    for actor in (first, second):
        chat_call_feed.handle(actor, f"/feed digest at {digest_at}")
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    history = CallHistoryStore(str(path))
    clock = [start]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])

    async def seed(seq, ended=None):
        end = datetime.fromtimestamp(ended if ended is not None else clock[0], timezone.utc)
        assert await history.save(
            CallRecord(
                id=f"record-{seq}",
                call_id=f"native-{seq}",
                start_time=end,
                end_time=end,
                caller_name="private-name",
                outcome="completed",
            )
        )

    async def op(operation, **args):
        return await chat_subscriptions.exchange({"channel": "telegram", **source(), "op": operation, **args})

    return store, first, second, clock, seed, op


@pytest.mark.asyncio
async def test_fifty_calls_are_accounted_for_by_each_recipient_across_paced_native_attempts(
    feed,
):
    store, first, second, clock, seed, op = feed
    started = clock[0]
    sent = {first.link_id: [], second.link_id: []}
    for step in range(42):
        clock[0] = started + step * 15
        if step < 40:
            await seed(step * 2)
            if step < 10:
                await seed(step * 2 + 1)
        for item in (await op("list"))["items"]:
            claim = await op("claim", handle=item["handle"])
            packet = await op("attempt", receipt=claim["receipt"])
            if "card" in packet:
                sent[item["handle"]].append((clock[0], packet["card"]))
                await op("finish", receipt=claim["receipt"], outcome="sent")
    for _ in range(18):
        clock[0] += 60
        for item in (await op("list"))["items"]:
            claim = await op("claim", handle=item["handle"])
            packet = await op("attempt", receipt=claim["receipt"])
            sent[item["handle"]].append((clock[0], packet["card"]))
            await op("finish", receipt=claim["receipt"], outcome="sent")
    for actor in (first, second):
        packets = sent[actor.link_id]
        assert any(card["kind"] == "feed_overflow" for _, card in packets)
        total = 0
        for at, card in packets:
            assert sum(at - 300 < prev <= at for prev, _ in packets) <= 4
            assert sum(at - 300 < prev <= at and c["kind"] == "call_feed" for prev, c in packets) <= 3
            if card["kind"] == "call_feed":
                total += 1
                continue
            assert "private-name" not in str(card) and "record-" not in str(card)
            button = card["buttons"][0]
            assert button["action"] == "feed_list" and button["version"] == 1
            key = button["item_id"]
            assert (
                re.fullmatch("[0-9a-f]{32}", key)
                and button["hash"] == hashlib.sha256(("feed_list:" + key).encode()).hexdigest()
            )
            with store.transaction() as db:
                total += db.execute("SELECT COUNT(*) FROM chat_feed_batch_items WHERE batch=?", (key,)).fetchone()[0]
            wrong = second if actor == first else first
            assert "unavailable" in chat_call_feed.list_batch(wrong, key)["text"].lower()
        assert total == 50
        with store.transaction() as db:
            stored = db.execute(
                """SELECT i.record_id FROM chat_feed_batch_items i
                JOIN chat_feed_batches b ON b.batch=i.batch WHERE b.visible=1 AND b.link_id=?""",
                (actor.link_id,),
            ).fetchall()
        assert len(stored) == 50
        assert {row[0] for row in stored} == {f"record-{i}" for i in [*range(20), *range(20, 80, 2)]}


async def attempted(op, actor):
    claim = await op("claim", handle=actor.link_id)
    assert "card" not in claim
    return claim["receipt"], await op("attempt", receipt=claim["receipt"])


@pytest.mark.asyncio
async def test_expired_attempt_retains_exact_uncertain_membership_and_late_calls_get_their_own_delivery(
    feed,
):
    store, actor, other, clock, seed, op = feed
    first = clock[0]
    for i in range(25):
        await seed(i)
    for i in range(3):
        receipt, packet = await attempted(op, actor)
        assert packet["card"]["kind"] == "call_feed"
        await op("finish", receipt=receipt, outcome="uncertain" if i == 0 else "sent")
        clock[0] += 15
    lease = await op("claim", handle=actor.link_id)
    assert "card" not in lease
    clock[0] += 61
    await seed(25, ended=first)
    receipt, packet = await attempted(op, actor)
    batch = packet["card"]["buttons"][0]["item_id"]
    assert packet["card"]["fields"][0][1].startswith("22 ")
    clock[0] += 61
    await op("list")
    recovery = chat_call_feed.handle(actor, "/feed uncertain")
    uncertain = re.findall(r"/call list ([0-9a-f]{32})", recovery)
    assert len(uncertain) == 2 and batch in uncertain
    assert not re.findall(r"/call list ([0-9a-f]{32})", chat_call_feed.handle(other, "/feed uncertain"))
    all_ids = set()
    for handle in uncertain:
        while handle:
            page = chat_call_feed.list_batch(actor, handle)["text"]
            assert "record-" not in page and "private-name" not in page
            refs = re.findall(r"/call open ([0-9a-f]{32})", page)
            assert 1 <= len(refs) <= 8
            with store.transaction() as db:
                all_ids.update(
                    db.execute(
                        "SELECT record_id FROM call_feed_references WHERE token=?",
                        (ref,),
                    ).fetchone()[0]
                    for ref in refs
                )
            pages = re.findall(r"Next page: /call list ([0-9a-f]{32})", page)
            handle = pages[0] if pages else None
    assert all_ids == {f"record-{i}" for i in [0, *range(3, 25)]}
    clock[0] += 300
    receipt, packet = await attempted(op, actor)
    assert packet["card"]["kind"] == "call_feed"
    await op("finish", receipt=receipt, outcome="sent")
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT last_occurrence FROM chat_subscriptions WHERE handle=?",
                (actor.link_id,),
            ).fetchone()[0]
            == 26
        )


@pytest.mark.asyncio
async def test_channel_budget_serializes_competing_attempts_and_holds_without_advancing(
    feed,
):
    import asyncio

    store, first, second, clock, seed, op = feed
    await seed(1)
    receipts = [(await op("claim", handle=a.link_id))["receipt"] for a in (first, second)]
    with store.transaction() as db:
        db.executemany(
            "INSERT INTO chat_feed_attempts VALUES('other','telegram',?,?,0)",
            [(first.installation_binding, clock[0])] * 11,
        )
    packets = await asyncio.gather(*(op("attempt", receipt=r) for r in receipts))
    assert sorted("card" in p for p in packets) == [False, True]
    blocked = (first, second)[next(i for i, p in enumerate(packets) if "card" not in p)]
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT last_occurrence FROM chat_subscriptions WHERE handle=?",
                (blocked.link_id,),
            ).fetchone()[0]
            == 0
        )
        assert db.execute("SELECT count(*) FROM chat_feed_attempts").fetchone()[0] == 12
    clock[0] += 60
    _, packet = await attempted(op, blocked)
    assert packet["card"]["kind"] == "call_feed"


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", [False, True])
async def test_uncertain_cloud_notice_retains_batch_until_reply_and_contains_no_call_data(feed, crash):
    import json

    store, first, _, clock, seed, _ = feed
    actor = link(store.get(first.on_behalf_of.id), "whatsapp", "synthetic-peer")
    clock[0] = max(clock[0], int(chat_call_feed.settings(actor).started_at) + 1)
    chat_call_feed.handle(actor, f"/feed digest at {datetime.fromtimestamp(clock[0] - 60, timezone.utc):%H:%M}")
    binding = source("whatsapp")

    async def op(operation, **args):
        return await chat_subscriptions.exchange({"channel": "whatsapp", **binding, "op": operation, **args})

    with store.transaction() as db:
        db.execute(
            "UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'",
            (
                json.dumps(
                    {
                        "mode": "WHATSAPP-BUSINESS",
                        "template_name": "notice",
                        "template_language": "en",
                        "template_layout": "report_notice_no_parameters",
                    }
                ),
            ),
        )
        db.executemany(
            "INSERT INTO chat_feed_attempts VALUES(?,?,?,?,1)",
            [(actor.link_id, actor.channel, actor.installation_binding, clock[0])] * 3,
        )
    await seed(1)
    await seed(2)
    receipt, notice = await attempted(op, actor)
    assert notice["mode"] == "template" and "text" not in notice and "card" not in notice
    if crash:
        clock[0] += 61
    else:
        assert await op("finish", receipt=receipt, outcome="uncertain") == {"state": "uncertain"}
    assert not (await op("list"))["items"]
    with store.transaction() as db:
        row = db.execute(
            "SELECT last_occurrence, state FROM chat_subscriptions WHERE handle=?",
            (actor.link_id,),
        ).fetchone()
        assert tuple(row) == (0, "held")
        assert (
            db.execute("SELECT template_verified FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()[0]
            == 0
        )
    clock[0] += 300
    chat_subscriptions.observe_customer(actor.external_id, clock[0], **binding)
    receipt, packet = await attempted(op, actor)
    assert packet["mode"] == "text" and packet["card"]["fields"][0][1].startswith("2 ")
    await op("finish", receipt=receipt, outcome="sent")


@pytest.mark.asyncio
async def test_single_card_exposes_listen_only_for_current_recording_without_exposing_internal_keys(feed, monkeypatch):
    from services import call_feed_content

    _, actor, _, _, seed, op = feed
    await seed(0)
    monkeypatch.setattr(
        call_feed_content,
        "has_recording",
        lambda record_id, current: record_id == "record-0" and current == actor,
    )
    _, packet = await attempted(op, actor)
    assert any(b["action"] == "call_listen" for b in packet["card"]["buttons"])
    assert "_record_id" not in str(packet) and "_has_recording" not in str(packet)


@pytest.mark.asyncio
async def test_group_outage_holds_without_cursor_change_then_digest_grant_and_history_deletion_are_observed(
    feed, monkeypatch
):
    import os
    import sqlite3

    store, actor, _, clock, seed, op = feed
    for seq in range(7):
        await seed(seq)
    for n in range(3):
        receipt, _ = await attempted(op, actor)
        await op("finish", receipt=receipt, outcome="sent")
        clock[0] += 15
    claim = await op("claim", handle=actor.link_id)
    history_path = os.environ["CALL_HISTORY_DB_PATH"]
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", history_path + ".absent")
    assert await op("attempt", receipt=claim["receipt"]) == {"state": "held"}
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT last_occurrence FROM chat_subscriptions WHERE handle=?",
                (actor.link_id,),
            ).fetchone()[0]
            == 3
        )
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", history_path)
    clock[0] += 61
    claim = await op("claim", handle=actor.link_id)
    chat_call_feed.handle(actor, "/feed digest only")
    assert await op("attempt", receipt=claim["receipt"]) == {"state": "held"}
    chat_call_feed.handle(actor, "/feed every call")
    clock[0] += 61
    for seq in range(7, 11):
        await seed(seq)
    receipt, packet = await attempted(op, actor)
    batch = packet["card"]["buttons"][0]["item_id"]
    await op("finish", receipt=receipt, outcome="sent")
    with sqlite3.connect(history_path) as db:
        db.execute("DELETE FROM call_records WHERE id='record-8'")
    page = chat_call_feed.list_batch(actor, batch)["text"]
    assert "2. Removed from Call History" in page and page.count("/call open ") == 3
    chat_links.remove_link(actor.link_id, owner=actor.on_behalf_of.id)
    assert "unavailable" in chat_call_feed.list_batch(actor, batch)["text"].lower()


@pytest.mark.asyncio
async def test_signed_delivery_and_message_routes_open_only_recipients_opaque_overflow(feed, signed):
    from .test_call_feed_actions import stage

    _, actor, other, clock, seed, _ = feed
    route = "/internal/chat/deliveries"

    def exchange(op, **params):
        received = signed(route, {"channel": "telegram", **source(), "op": op, **params})
        assert received.status_code == 200
        return received.json()

    for i in range(6):
        await seed(i)
    for i in range(4):
        assert actor.link_id in [v["handle"] for v in exchange("list")["items"]]
        receipt = exchange("claim", handle=actor.link_id)["receipt"]
        card = exchange("attempt", receipt=receipt)["card"]
        exchange("finish", receipt=receipt, outcome="sent")
        clock[0] += 15
    assert card["kind"] == "feed_overflow"
    command = "/call list " + card["buttons"][0]["item_id"]
    assert "unavailable" in stage(signed, command, peer=other.external_id).json()["text"].lower()
    reply = stage(signed, command, peer=actor.external_id).json()
    refs = re.findall(r"/call open [0-9a-f]{32}", reply["text"])
    assert len(refs) == 3 and reply["receipt"]
    opened = stage(signed, refs[0], peer=actor.external_id).json()
    assert opened["card"]["kind"] == "call_feed"
    assert "record-" not in repr(opened) and "native-" not in repr(opened)


@pytest.mark.asyncio
async def test_slack_overflow_commands_are_typeable_and_telegram_budget_is_independent(feed):
    store, first, _, clock, seed, telegram = feed
    actor = link(store.get(first.on_behalf_of.id), "slack", "fixture-user")
    clock[0] += 2
    for i in range(12):
        await seed(i)
    with store.transaction() as db:
        db.executemany(
            "INSERT INTO chat_feed_attempts VALUES(?,?,?,?,1)",
            [(actor.link_id, "slack", actor.installation_binding, clock[0])] * 3,
        )

    async def op(operation, **args):
        return await chat_subscriptions.exchange({"channel": "slack", **source("slack"), "op": operation, **args})

    receipt, packet = await attempted(op, actor)
    key = packet["card"]["buttons"][0]["item_id"]
    await op("finish", receipt=receipt, outcome="uncertain")
    page = chat_call_feed.list_batch(actor, key)["text"]
    assert "/call" not in page and "call open " in page and "Next page: call list " in page
    assert f"call list {key}" in chat_call_feed.handle(actor, "feed uncertain")
    assert "/call" not in chat_call_feed.handle(actor, "feed uncertain")
    _, direct = await attempted(telegram, first)
    assert direct["card"]["kind"] == "call_feed"


@pytest.mark.asyncio
async def test_leaving_digest_only_skips_existing_calls_but_keeps_late_recorded_calls(feed, monkeypatch):
    import os

    store, actor, _, clock, seed, op = feed
    await seed(0)
    claimed = await op("claim", handle=actor.link_id)
    chat_call_feed.handle(actor, "/feed digest only")
    for index in range(1, 30):
        await seed(index)
    with monkeypatch.context() as missing:
        missing.setenv("CALL_HISTORY_DB_PATH", os.environ["CALL_HISTORY_DB_PATH"] + ".absent")
        assert "digest only" in chat_call_feed.handle(actor, "/feed every call").lower()
        assert chat_call_feed.settings(actor).level == "digest_only"
    assert "set to every call" in chat_call_feed.handle(actor, "/feed every call")
    try:
        reply = await op("attempt", receipt=claimed["receipt"])
    except chat_subscriptions.Conflict:
        pass
    else:
        assert reply == {"state": "held"}
    assert actor.link_id not in {item["handle"] for item in (await op("list"))["items"]}
    clock[0] += 65
    await seed(30, ended=clock[0] - 65)
    receipt, packet = await attempted(op, actor)
    assert packet["card"]["kind"] == "call_feed"
    await op("finish", receipt=receipt, outcome="sent")
    with store.transaction() as db:
        assert db.execute("SELECT last_occurrence FROM chat_subscriptions WHERE handle=?", (actor.link_id,)).fetchone()[0] == 31


@pytest.mark.asyncio
async def test_first_card_welcome_and_uncertain_notice_survive_lost_receipt_until_acknowledged(feed):
    _, actor, other, clock, seed, op = feed
    for n in range(4):
        await seed(n)
    receipt, packet = await attempted(op, actor)
    assert "welcome" in str(packet["card"]["fields"]).lower() and "/feed" in str(packet["card"]["fields"])
    assert "forget this conversation" in str(packet["card"]["fields"]).lower()
    assert "list notes" in str(packet["card"]["fields"]).lower()
    clock[0] += 75
    await op("list")
    clock[0] += 15
    receipt, packet = await attempted(op, actor)
    assert "/feed uncertain" in str(packet["card"]["fields"])
    assert "welcome" in str(packet["card"]["fields"]).lower()
    await op("finish", receipt=receipt, outcome="held")
    clock[0] += 65
    receipt, packet = await attempted(op, actor)
    assert "/feed uncertain" in str(packet["card"]["fields"])
    await op("finish", receipt=receipt, outcome="sent")
    clock[0] += 301
    receipt, packet = await attempted(op, actor)
    assert "/feed uncertain" not in str(packet["card"]["fields"])
    assert "welcome" not in str(packet["card"]["fields"]).lower()
    assert "/call list " in chat_call_feed.handle(actor, "/feed uncertain")
    _, packet = await attempted(op, other)
    assert "/feed uncertain" not in str(packet["card"]["fields"])


@pytest.mark.asyncio
async def test_uncertain_delivery_is_announced_in_next_digest(feed):
    _, actor, _, clock, seed, op = feed
    await seed(0)
    receipt, _ = await attempted(op, actor)
    await op("finish", receipt=receipt, outcome="uncertain")
    chat_call_feed.handle(actor, "/feed digest only")
    clock[0] += 86400
    handle = hashlib.sha256(f"ava-call-digest:{actor.link_id}".encode()).hexdigest()[:32]
    receipt = (await op("claim", handle=handle))["receipt"]
    digest = await op("attempt", receipt=receipt)
    assert "/feed uncertain" in digest["text"] and "record-0" not in digest["text"]
    await op("finish", receipt=receipt, outcome="sent")
    clock[0] += 86400
    receipt = (await op("claim", handle=handle))["receipt"]
    assert "/feed uncertain" not in (await op("attempt", receipt=receipt))["text"]


@pytest.mark.asyncio
async def test_channel_turns_offer_each_due_recipient_a_slot_before_seconds(feed):
    store, first, second, clock, seed, op = feed
    actors = [first, second]
    for i in range(12):
        account = store.create(f"extra-{i}", "generated-test-password", "admin", [])
        actors.append(link(account, "telegram", str(3200 + i)))
    clock[0] = max(clock[0], int(chat_call_feed.settings(actors[-1]).started_at) + 1)
    await seed(100)
    receipt, _ = await attempted(op, first)
    await op("finish", receipt=receipt, outcome="sent")
    clock[0] += 86400
    await seed(0)
    # Each person is due both a digest and a call. An earlier tick already
    # served the first administrator, and both of their leases are oldest.
    with store.transaction() as db:
        db.execute("UPDATE chat_subscriptions SET updated=0 WHERE link_id=?", (first.link_id,))
        owners = dict(db.execute("SELECT handle,link_id FROM chat_subscriptions"))
    listed = [owners[row["handle"]] for row in (await op("list"))["items"]]
    assert len(set(listed[:14])) == 14 and first.link_id not in listed[:13]
    for item in (await op("list"))["items"][:12]:
        receipt = (await op("claim", handle=item["handle"]))["receipt"]
        packet = await op("attempt", receipt=receipt)
        assert "card" in packet or "text" in packet
        await op("finish", receipt=receipt, outcome="sent")
    assert not (await op("list"))["items"]
    clock[0] += 61
    next_two = [owners[row["handle"]] for row in (await op("list"))["items"][:2]]
    assert set(next_two) == set(listed[:14]) - set(listed[:12])


@pytest.mark.asyncio
@pytest.mark.parametrize("acknowledged", (True, False))
async def test_first_card_supplies_welcome_only_if_linking_menu_was_not_confirmed(feed, acknowledged):
    from api import chat_gateway
    from .test_call_feed_actions import payload

    _, actor, _, _, seed, op = feed
    request = payload("/feed welcome", peer=actor.external_id)
    menu = await chat_gateway.handle_message(request)
    assert menu["card"]["kind"] == "feed_settings"
    assert "AI writes the summary from the conversation" in str(menu["card"]["fields"])
    delivery = {key: value for key, value in request.items() if key not in {"text", "want_receipt"}}
    for kind in (("check_delivery", "delivered") if acknowledged else ("check_delivery",)):
        assert await chat_gateway.handle_message({**delivery, "kind": kind, "receipt": menu["receipt"]}) == {"accepted": True}
    await seed(0)
    _, packet = await attempted(op, actor)
    assert ("Welcome to your call feed" in str(packet["card"]["fields"])) is not acknowledged
    assert ("AI writes the summary from the conversation" in str(packet["card"]["fields"])) is not acknowledged

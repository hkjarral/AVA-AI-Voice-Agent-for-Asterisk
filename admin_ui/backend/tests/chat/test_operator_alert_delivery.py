import pytest

from services import (
    alerts,
    chat_alert_evaluator,
    chat_call_feed,
    chat_links,
    chat_subscriptions,
)
from services import chat_operator_notices as notices
from .installations import source
from .test_call_feed_settings import link, site


@pytest.fixture(params=[False, True], ids=['away_from_digest', 'crosses_digest'])
def digest_clock(monkeypatch, request):
    """Own this lease test's civil time and exercise a genuinely separate due digest."""
    from datetime import datetime, timezone
    stamp = datetime(2026, 12, 4, 17, 58, 45, tzinfo=timezone.utc).timestamp() if request.param else datetime(2026, 12, 4, 12, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(chat_links, '_now', lambda: stamp)
    monkeypatch.setattr(chat_subscriptions, '_zone', lambda: 'UTC')
    return request.param


def remaining_digest(store, person, crosses_digest):
    if not crosses_digest:
        return {'items': []}
    with store._connect() as db:
        rows = db.execute("SELECT handle FROM chat_subscriptions WHERE link_id=? AND json_extract(event_spec,'$.kind')=?", (person.link_id, chat_call_feed.DIGEST_KIND)).fetchall()
    assert len(rows) == 1
    return {'items': [{'handle': rows[0]['handle'], 'state': 'due'}]}


def record(kind, stamp, *, resolve=False):
    with alerts._db() as db:
        chat_alert_evaluator._tables(db)
        alerts._episode(db, kind, "private-caller-canary", not resolve, stamp)
        incident = db.execute(
            "SELECT id FROM alerts WHERE kind=? ORDER BY rowid DESC LIMIT 1", (kind,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,?,?)",
            (incident, "resolved" if resolve else "opened", stamp),
        )


async def exchange(op, **fields):
    return await chat_subscriptions.exchange(
        {"channel": "telegram", **source(), "op": op, **fields}
    )


@pytest.mark.asyncio
async def test_episodes_reach_only_linked_admin_once_in_order_without_private_data(
    site, monkeypatch
):
    _, admin, viewer = site
    person = link(admin, "telegram", "owner")
    link(viewer, "telegram", "viewer")
    chat_links.allow_group("telegram", "-999", owner=admin.id)
    start = int(chat_call_feed.settings(person).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: start + 5)
    record("caller_waiting", start)
    record("caller_waiting", start + 1, resolve=True)
    for _ in range(2):
        notices.stage(start + 5)
    for label in ("Caller waiting",):
        listing = await exchange("list")
        assert len(listing["items"]) == 1
        claim = await exchange("claim", handle=listing["items"][0]["handle"])
        attempt = await exchange("attempt", receipt=claim["receipt"])
        assert (
            attempt["destination"] == "owner"
            and attempt["destination_kind"] == "direct"
        )
        assert label.lower() in attempt[
            "text"
        ].lower() and "private-caller-canary" not in str(attempt)
        assert await exchange("finish", receipt=claim["receipt"], outcome="sent") == {
            "state": "sent"
        }
    assert await exchange("list") == {"items": []}


@pytest.mark.parametrize(("critical", "alias"), [("phone_line_down", "line"), ("agent_failing", "agent")])
@pytest.mark.asyncio
async def test_quiet_hours_mute_and_revocation_before_send(site, monkeypatch, critical, alias):
    _, admin, _ = site
    # Explicitly enable the synthetic critical source in this recipient-policy test.
    monkeypatch.setattr(notices, "enabled", lambda db, kind: True)
    person = link(admin, "telegram", "owner")
    start = int(chat_call_feed.settings(person).started_at) + 2
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: start + 5)
    monkeypatch.setattr(
        chat_subscriptions, "quiet_now", lambda now, zone, begin, end: bool(begin)
    )
    chat_call_feed.handle(person, "/feed quiet hours 22:00-06:00")
    record("caller_waiting", start)
    record(critical, start)
    notices.stage(start + 5)
    listing = await exchange("list")
    assert len(listing["items"]) == 1
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    assert "silenced" in notices.handle(person, f"/alerts mute {alias}").lower()
    assert await exchange("attempt", receipt=claim["receipt"]) == {"state": "held"}
    chat_call_feed.handle(person, "/feed quiet hours off")
    listing = await exchange("list")
    assert len(listing["items"]) == 1
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    chat_links.remove_link(person.link_id, owner=admin.id)
    with pytest.raises(chat_subscriptions.Conflict):
        await exchange("attempt", receipt=claim["receipt"])


async def claim_one():
    listing = await exchange("list")
    assert len(listing["items"]) == 1
    return await exchange("claim", handle=listing["items"][0]["handle"])


@pytest.mark.asyncio
async def test_same_second_phases_and_uncertain_finish_are_not_replayed(
    site, monkeypatch
):
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)
    record("caller_waiting", now - 1, resolve=True)
    claim = await claim_one()
    assert "Earlier:" in (await exchange("attempt", receipt=claim["receipt"]))["text"]
    assert await exchange("finish", receipt=claim["receipt"], outcome="uncertain") == {
        "state": "uncertain"
    }
    assert await exchange("list") == {"items": []}


@pytest.mark.asyncio
async def test_lease_expiry_after_native_attempt_cannot_replay(site, monkeypatch):
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    record("caller_waiting", clock[0] - 1)
    claim = await claim_one()
    assert (await exchange("attempt", receipt=claim["receipt"]))["mode"] == "text"
    clock[0] += chat_subscriptions.LEASE + 1
    assert await exchange("list") == {"items": []}
    with pytest.raises(chat_subscriptions.Conflict):
        await exchange("attempt", receipt=claim["receipt"])


@pytest.mark.asyncio
async def test_independent_admin_links_receive_each_phase_once(site, monkeypatch):
    _, admin, _ = site
    first = link(admin, "telegram", "first")
    link(admin, "telegram", "second")
    now = int(chat_call_feed.settings(first).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)
    listing = await exchange("list")
    assert len(listing["items"]) == 2
    peers = set()
    for item in listing["items"]:
        claim = await exchange("claim", handle=item["handle"])
        attempt = await exchange("attempt", receipt=claim["receipt"])
        peers.add(attempt["destination"])
        await exchange("finish", receipt=claim["receipt"], outcome="sent")
    assert peers == {"first", "second"}
    assert await exchange("list") == {"items": []}


@pytest.mark.asyncio
async def test_demotion_and_operator_disable_at_send_hold_fixed_text(site, monkeypatch):
    store, admin, _ = site
    person = link(admin, "telegram", "owner")
    store.create("keeper-admin", "synthetic-password", "admin", ())
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)
    claim = await claim_one()
    monkeypatch.setattr(notices, "enabled", lambda db, kind: False)
    assert await exchange("attempt", receipt=claim["receipt"]) == {"state": "held"}
    monkeypatch.setattr(notices, "enabled", lambda db, kind: True)
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now + 61)
    claim = await claim_one()
    store.update(admin.id, role="viewer")
    assert await exchange("attempt", receipt=claim["receipt"]) == {"state": "held"}


@pytest.mark.asyncio
async def test_source_clone_rebases_without_replaying_then_delivers_new_phase(
    site, monkeypatch
):
    import shutil

    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    record("caller_waiting", clock[0] - 1)
    claim = await claim_one()
    await exchange("attempt", receipt=claim["receipt"])
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    path = alerts._path()
    replacement = path.with_suffix(".replacement")
    shutil.copyfile(path, replacement)
    replacement.replace(path)
    assert await exchange("list") == {"items": []}
    record("caller_waiting", clock[0] + 1, resolve=True)
    clock[0] += 2
    claim = await claim_one()
    assert "Resolved:" in (await exchange("attempt", receipt=claim["receipt"]))["text"]


@pytest.mark.asyncio
async def test_pruned_empty_journal_keeps_monotonic_sequence(site, monkeypatch):
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)
    claim = await claim_one()
    await exchange("attempt", receipt=claim["receipt"])
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    with alerts._db() as db:
        before = db.execute("SELECT max(seq) FROM chat_alert_transitions").fetchone()[0]
        db.execute("DELETE FROM chat_alert_transitions")
    assert await exchange("list") == {"items": []}
    record("caller_waiting", now, resolve=True)
    with alerts._db() as db:
        assert (
            db.execute("SELECT max(seq) FROM chat_alert_transitions").fetchone()[0]
            > before
        )
    claim = await claim_one()
    assert "Resolved:" in (await exchange("attempt", receipt=claim["receipt"]))["text"]


def test_legacy_journal_upgrades_preserving_three_field_scan_abi(site):
    with alerts._db() as db:
        db.execute(
            "CREATE TABLE chat_alert_transitions(alert_id TEXT,phase TEXT,at REAL,PRIMARY KEY(alert_id,phase))"
        )
        db.execute("INSERT INTO chat_alert_transitions VALUES('a','opened',100)")
        db.execute("INSERT INTO chat_alert_transitions VALUES('a','resolved',100)")
    rows = chat_alert_evaluator.transitions()
    assert rows == [
        {"alert_id": "a", "phase": "opened", "at": 100},
        {"alert_id": "a", "phase": "resolved", "at": 100},
    ]
    with alerts._db() as db:
        db.execute("DELETE FROM chat_alert_transitions")
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES('b','opened',100)"
        )
        assert db.execute("SELECT seq FROM chat_alert_transitions").fetchone()[0] == 3


@pytest.mark.asyncio
async def test_actual_process_kill_after_committed_attempt_does_not_replay(
    site, monkeypatch
):
    import json, os, subprocess, sys

    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)
    claim = await claim_one()
    payload = {
        "channel": "telegram",
        **source(),
        "op": "attempt",
        "receipt": claim["receipt"],
    }
    script = (
        "import asyncio,os\nfrom services import chat_subscriptions as s\n"
        f"s._now=lambda:{now}\n"
        f"result=asyncio.run(s.exchange({payload!r}))\n"
        "assert result['mode']=='text'\nos._exit(0)\n"
    )
    worker = subprocess.run(
        [sys.executable, "-c", script],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert worker.returncode == 0, worker.stderr
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now + 61)
    assert await exchange("list") == {"items": []}


@pytest.mark.asyncio
async def test_whatsapp_holds_without_window_and_static_template_never_carries_alert(
    site, monkeypatch, digest_clock
):
    import json

    store, admin, _ = site
    person = link(admin, "whatsapp", "synthetic-peer")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])

    async def post(op, **fields):
        return await chat_subscriptions.exchange(
            {"channel": "whatsapp", **source("whatsapp"), "op": op, **fields}
        )

    with store.transaction() as db:
        db.execute(
            "UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'",
            (json.dumps({"mode": "WHATSAPP-BUSINESS"}),),
        )
    record("caller_waiting", clock[0] - 1)
    listing = await post("list")
    assert len(listing["items"]) == 1
    notice_handle = listing["items"][0]["handle"]
    assert await post("claim", handle=listing["items"][0]["handle"]) == {
        "state": "held"
    }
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
    clock[0] += 61
    listing = await post("list")
    claim = await post("claim", handle=listing["items"][0]["handle"])
    assert claim["mode"] == "template" and "text" not in claim
    assert "private-caller-canary" not in str(claim)
    assert (await post("attempt", receipt=claim["receipt"]))["mode"] == "template"
    assert await post("finish", receipt=claim["receipt"], outcome="uncertain") == {
        "state": "uncertain"
    }
    clock[0] += 61
    assert await post("list") == remaining_digest(store, person, digest_clock)
    chat_subscriptions.observe_customer(
        "synthetic-peer", clock[0], **source("whatsapp")
    )
    listing = await post("list")
    expected_handles = [notice_handle] + [item['handle'] for item in remaining_digest(store, person, digest_clock)['items']]
    assert sorted(item['handle'] for item in listing['items']) == sorted(expected_handles)
    claim = await post("claim", handle=notice_handle)
    attempt = await post("attempt", receipt=claim["receipt"])
    assert attempt["mode"] == "text" and "Caller waiting" in attempt["text"]
    await post("finish", receipt=claim["receipt"], outcome="sent")
    assert await post("list") == remaining_digest(store, person, digest_clock)


@pytest.mark.asyncio
async def test_delivery_scans_after_old_first_page_and_source_rewind_is_fenced(
    site, monkeypatch
):
    import sqlite3
    from contextlib import closing

    _, admin, _ = site
    # More old transitions than the legacy public scan's 100-row maximum.
    for index in range(55):
        record("caller_waiting", float(index * 2 + 1))
        record("caller_waiting", float(index * 2 + 2), resolve=True)
    with alerts._db() as db:
        chat_alert_evaluator._tables(db)
    original = alerts._path().read_bytes()
    person = link(admin, "telegram", "owner")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    record("caller_waiting", clock[0] - 1)
    claim = await claim_one()
    assert "Observed:" in (await exchange("attempt", receipt=claim["receipt"]))["text"]
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    # Restore earlier bytes to the same inode: the sequence/anchor fence must
    # detect this even when the file identity and private source key survive.
    alerts._path().write_bytes(original)
    assert await exchange("list") == {"items": []}
    record("caller_waiting", clock[0] - 1)
    assert await exchange("list") == {"items": []}
    record("caller_waiting", clock[0] + 1, resolve=True)
    clock[0] += 2
    claim = await claim_one()
    assert "Resolved:" in (await exchange("attempt", receipt=claim["receipt"]))["text"]


def test_group_cannot_change_direct_mute_and_deleted_link_removes_state(site):
    store, admin, _ = site
    person = link(admin, "telegram", "owner")
    chat_links.allow_group("telegram", "group", owner=admin.id)
    from services import chat_authority

    group = chat_authority.resolve("telegram", "owner", "group", **source())
    assert "direct chat" in notices.handle(group, "/alerts mute all")
    assert "silenced" in notices.handle(person, "/alerts mute waiting")
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT muted FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
                (person.link_id, "caller_waiting"),
            ).fetchone()[0]
            == 1
        )
    chat_links.remove_link(person.link_id, owner=admin.id)
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_operator_notice_cursor WHERE link_id=?",
                (person.link_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM chat_subscriptions WHERE link_id=?",
                (person.link_id,),
            ).fetchone()[0]
            == 0
        )


@pytest.mark.asyncio
async def test_operator_switch_contract_is_rechecked_after_claim(site, monkeypatch):
    import sys
    from types import SimpleNamespace

    switches = {"caller_waiting": True}
    monkeypatch.setitem(
        sys.modules,
        "services.chat_alert_settings",
        SimpleNamespace(read_in=lambda db: {"enabled": switches}),
    )
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)
    claim = await claim_one()
    switches["caller_waiting"] = False
    assert await exchange("attempt", receipt=claim["receipt"]) == {"state": "held"}


@pytest.mark.asyncio
async def test_positive_native_hold_can_retry_but_uncertain_cannot(site, monkeypatch, digest_clock):
    store, admin, _ = site
    person = link(admin, "telegram", "owner")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    record("caller_waiting", clock[0] - 1)
    claim = await claim_one()
    await exchange("attempt", receipt=claim["receipt"])
    assert await exchange("finish", receipt=claim["receipt"], outcome="held") == {
        "state": "held"
    }
    clock[0] += 61
    claim = await claim_one()
    assert (
        "Caller waiting"
        in (await exchange("attempt", receipt=claim["receipt"]))["text"]
    )
    await exchange("finish", receipt=claim["receipt"], outcome="uncertain")
    clock[0] += 61
    assert await exchange("list") == remaining_digest(store, person, digest_clock)


@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["/alerts mute waiting", "alerts mute waiting"])
async def test_signed_chat_mute_route_uses_current_direct_sender(site, words):
    from api import chat_gateway

    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    answer = await chat_gateway.handle_message(
        {
            "channel": "telegram",
            **source(),
            "external_id": "owner",
            "conversation_id": "owner",
            "is_group": False,
            "text": words,
        }
    )
    assert "silenced" in str(answer).lower()
    with chat_links._store().transaction() as db:
        assert (
            db.execute(
                "SELECT muted FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
                (person.link_id, "caller_waiting"),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel,peer",
    [
        ("telegram", "12345"),
        ("slack", "UOWNER"),
        ("whatsapp", "15555550123@s.whatsapp.net"),
    ],
)
async def test_production_native_scheduler_delivers_fixed_episode_once(
    site, monkeypatch, channel, peer
):
    from .native_bot_bridge import run_native_bot

    _, admin, _ = site
    person = link(admin, channel, peer)
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    record("caller_waiting", now - 1)

    if channel == "whatsapp":
        with chat_links._store().transaction() as db:
            db.execute(
                "UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'",
                ('{"mode":"WHATSAPP-BAILEYS"}',),
            )
    result = await run_native_bot({"mode": "deliver", "channel": channel,
                                   "scope": {"channel": channel, **source(channel)}}, chat_subscriptions.exchange)
    sent = [item for item in result["calls"] if item[0] == "text"]
    assert len(sent) == 1 and "Caller waiting" in sent[0][2]
    assert "private-caller-canary" not in str(result["calls"])


def test_legacy_reports_keep_unowned_m3_alerts_and_ineligible_recipients(site):
    from services import chat_report_events

    _, admin, viewer = site
    person = link(admin, "telegram", "owner")
    reader = link(viewer, "telegram", "reader")
    now = int(chat_call_feed.settings(person).started_at) + 5
    record("caller_waiting", now - 1)
    with alerts._db() as db:
        alerts._episode(db, "agent_failing", "legacy-agent", True, now - 1)
        alerts._episode(db, "provider_down", "legacy-provider", True, now - 1)
    # Stage 5 adopts an existing M3 failure without emitting an opening notice.
    from services.chat_alert_conditions import Call, Failures
    from services.chat_alert_sources import Batch, Observation

    signal = Failures(
        known=True,
        observed_at=float(now),
        subject="legacy-agent",
        calls=tuple(
            Call(
                id=f"legacy-call:{index}",
                stage="greeting",
                at=float(now - 3 + index),
                outcome="failed",
                verified=True,
            )
            for index in range(3)
        ),
    )
    chat_alert_evaluator.apply(
        Batch((Observation(signal, "history_agent"),)), now=float(now)
    )
    owner_rows = chat_report_events._alert_rows(person, now - 2, now, now)
    viewer_rows = chat_report_events._alert_rows(reader, now - 2, now, now)
    assert {r[0] for r in owner_rows} == {"agent_failing", "provider_down"}
    assert {r[0] for r in viewer_rows} == {
        "caller_waiting",
        "agent_failing",
        "provider_down",
    }


@pytest.mark.asyncio
async def test_cloned_source_with_reserved_sequence_gap_allows_future_phase(
    site, monkeypatch
):
    import shutil

    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    record("caller_waiting", clock[0] - 1)
    claim = await claim_one()
    await exchange("attempt", receipt=claim["receipt"])
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    with alerts._db() as db:
        item = db.execute(
            "SELECT alert_id,phase,at FROM chat_alert_transitions"
        ).fetchone()
        db.execute(
            "INSERT OR IGNORE INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,?,?)",
            tuple(item),
        )
        assert (
            db.execute(
                "SELECT seq FROM sqlite_sequence WHERE name='chat_alert_transitions'"
            ).fetchone()[0]
            == 2
        )
    path = alerts._path()
    replacement = path.with_suffix(".clone")
    shutil.copyfile(path, replacement)
    replacement.replace(path)
    assert await exchange("list") == {"items": []}
    record("caller_waiting", clock[0] + 1, resolve=True)
    clock[0] += 2
    claim = await claim_one()
    assert "Resolved:" in (await exchange("attempt", receipt=claim["receipt"]))["text"]


@pytest.mark.asyncio
async def test_invalid_installation_cannot_provision_recipient_slots(site, monkeypatch):
    from unittest.mock import Mock

    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    staged = Mock(wraps=notices.stage)
    monkeypatch.setattr(notices, "stage", staged)
    with pytest.raises(chat_subscriptions.Conflict):
        await chat_subscriptions.exchange(
            {
                "channel": "telegram",
                **source(),
                "installation_binding": "0" * 32,
                "op": "list",
            }
        )
    with chat_links._store().transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_operator_notice_cursor WHERE link_id=?",
                (person.link_id,),
            ).fetchone()[0]
            == 0
        )


def test_malformed_operator_settings_module_cannot_enable_fallback_rules(
    site, monkeypatch
):
    import sys
    from types import SimpleNamespace

    monkeypatch.setitem(sys.modules, "services.chat_alert_settings", SimpleNamespace())
    with chat_links._store().transaction() as db:
        assert notices.enabled(db, "caller_waiting") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["uncertain", "held"])
async def test_whatsapp_kinds_share_one_uncertain_template_until_customer_reply(
    site, monkeypatch, outcome
):
    import json

    store, admin, _ = site
    person = link(admin, "whatsapp", "synthetic-peer")
    clock = [int(chat_call_feed.settings(person).started_at) + 5]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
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

    async def post(op, **fields):
        return await chat_subscriptions.exchange(
            {"channel": "whatsapp", **source("whatsapp"), "op": op, **fields}
        )

    record("caller_waiting", clock[0] - 1)
    record("callback_requested", clock[0] - 1)
    listing = await post("list")
    assert len(listing["items"]) == 2
    first = await post("claim", handle=listing["items"][0]["handle"])
    assert (await post("attempt", receipt=first["receipt"]))["mode"] == "template"
    await post("finish", receipt=first["receipt"], outcome=outcome)
    if outcome == "held":
        retry = await post("claim", handle=listing["items"][1]["handle"])
        assert (await post("attempt", receipt=retry["receipt"]))["mode"] == "template"
        await post("finish", receipt=retry["receipt"], outcome="uncertain")
    else:
        with pytest.raises(chat_subscriptions.Conflict):
            await post("claim", handle=listing["items"][1]["handle"])
    clock[0] += 61
    assert await post("list") == {"items": []}
    chat_subscriptions.observe_customer(
        "synthetic-peer", clock[0], **source("whatsapp")
    )
    listing = await post("list")
    assert len(listing["items"]) == 2
    for item in listing["items"]:
        claim = await post("claim", handle=item["handle"])
        assert (await post("attempt", receipt=claim["receipt"]))["mode"] == "text"
        await post("finish", receipt=claim["receipt"], outcome="sent")
    assert await post("list") == {"items": []}


@pytest.mark.asyncio
async def test_daily_information_opens_once_per_episode_and_never_sends_resolution(
    site, monkeypatch
):
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    monkeypatch.setattr(notices, "enabled", lambda db, kind: True)
    record("daily_all_is_well", now - 2)
    record("daily_all_is_well", now - 1, resolve=True)
    record("daily_all_is_well", now)
    for _ in range(2):
        claim = await claim_one()
        text = (await exchange("attempt", receipt=claim["receipt"]))["text"]
        assert text.startswith("Observed: Daily checks passed.")
        assert "in-scope provider serviceability" in text
        assert "No unresolved relevant alerts were observed" in text
        await exchange("finish", receipt=claim["receipt"], outcome="sent")
    assert await exchange("list") == {"items": []}


def test_alert_preferences_show_current_direct_chat_choices(site):
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    assert "Caller waiting — on" in notices.handle(person, "/alerts")
    assert "silenced" in notices.handle(person, "/alerts mute waiting").lower()
    report = notices.handle(person, "/alerts")
    assert "Caller waiting — muted" in report
    assert "Agent calls failing — on" in report
    assert "Phone line needs checking — on" in report

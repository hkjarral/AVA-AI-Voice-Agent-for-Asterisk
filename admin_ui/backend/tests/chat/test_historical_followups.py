"""Normal writer -> evaluator -> mounted History completion, across the event window."""

from datetime import datetime, timezone
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from services import (
    alerts,
    call_notes,
    chat_alert_sources as sources,
    chat_alert_evaluator as evaluator,
)
from src.core.call_history import CallHistoryStore, CallRecord
from .test_call_notes import notes


@pytest.mark.asyncio
async def test_unanswered_attempt_completed_by_other_admin_after_window_once(notes):
    client, current, people, path, _ = notes
    now = time.time() + 1
    saved = CallRecord(
        call_id="attempt-fixture",
        routing_method="ai_agent",
        context_name="desk",
        start_time=datetime.fromtimestamp(now - 1000, timezone.utc),
        end_time=datetime.fromtimestamp(now - 900, timezone.utc),
        diagnostics_snapshot={
            "stage_events": {
                "v": 1,
                "events": {},
                "transfer": {
                    "observations": [
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "requested",
                        },
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "failed",
                            "outcome": "unanswered",
                            "source": "engine",
                        },
                    ]
                },
            }
        },
    )
    assert await CallHistoryStore(str(path)).save(saved)
    key = evaluator._key()
    batch, _ = sources._history(now, [{"slug": "desk"}], key)
    transfers = [o for o in batch if o.driver == "history_transfer"]
    assert (
        len(transfers) == 1
    ), "historical followup remains observable beyond 300 seconds"
    evaluator.apply(sources.Batch(tuple(transfers)), now=now)
    with alerts._db() as db:
        db.execute("UPDATE alerts SET state='acknowledged'")
    evaluator.apply(sources.Batch(tuple(transfers)), now=now + 1)
    assert [t["phase"] for t in evaluator.transitions()] == ["opened"]
    current[0] = people["manager"]
    endpoint = f"/api/calls/{saved.id}/notes"
    task = client.get(endpoint).json()["notes"][0]
    assert task["done"] is False and task["kind"] == "follow_up"
    result = client.patch(
        f"{endpoint}/{task['id']}",
        json={"expected_version": task["version"], "done": True},
    )
    assert result.status_code == 200, result.text
    assert result.json()["notes"][0]["done_by"] == "manager"
    assert call_notes.open_followups(people["manager"])["total"] == 0
    observations, _ = sources._history(now + 2, [{"slug": "desk"}], key)
    with ThreadPoolExecutor(4) as pool:
        list(
            pool.map(
                lambda _: evaluator.apply(sources.Batch(observations), now=now + 2),
                range(4),
            )
        )
    evaluator.apply(sources.Batch(observations), now=now + 3)
    assert [t["phase"] for t in evaluator.transitions()] == ["opened", "resolved"]
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT state FROM alerts WHERE kind='unanswered_transfer'"
            ).fetchone()[0]
            == "resolved"
        )
        assert "manager" not in str(
            [tuple(r) for r in db.execute("SELECT * FROM chat_alert_transitions")]
        )


@pytest.mark.asyncio
async def test_deleted_or_legacy_done_callback_is_not_completion(notes):
    client, current, people, path, _ = notes
    current[0] = people["manager"]
    now = time.time() + 1
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO call_notes(id,record_id,author_id,author_name,text,follow_up,done,created_at,updated_at,version,kind,origin) VALUES('old-callback','one','agent','AVA','callback',1,0,'2020-01-01','2020-01-01',1,'call_back','agent')"
        )
    key = evaluator._key()
    observations, _ = sources._history(now, [], key)
    evaluator.apply(sources.Batch(observations), now=now)
    assert [t["phase"] for t in evaluator.transitions()] == ["opened"]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE call_notes SET done=1 WHERE id='old-callback'")
    observations, _ = sources._history(now + 1, [], key)
    evaluator.apply(sources.Batch(observations), now=now + 1)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM call_records WHERE id='one'")
    observations, _ = sources._history(now + 2, [], key)
    evaluator.apply(sources.Batch(observations), now=now + 2)
    assert [t["phase"] for t in evaluator.transitions()] == ["opened"]


from .test_call_feed_settings import site, link
from .test_operator_alert_delivery import exchange, claim_one


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["unanswered_transfer", "callback_requested"])
async def test_native_completion_current_authority_consent_once_and_open_digest(
    site, tmp_path, monkeypatch, kind
):
    from types import SimpleNamespace
    from services import (
        chat_call_feed,
        chat_subscriptions,
        call_feed_actions,
        chat_operator_notices as notices,
    )
    from services.principal import Principal
    from src.core import callback_requests

    store, admin, viewer = site
    owner = link(admin, "telegram", "owner")
    link(viewer, "telegram", "reader")
    manager = store.create("second-admin", "fictional-sample-password", "admin")
    principal = Principal(
        "user", manager.id, manager.username, manager.capabilities, True
    )
    clock = [int(chat_call_feed.settings(owner).started_at) + 30]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "native.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    # Keep the separately scheduled digest outside both follow-up polls.
    monkeypatch.setattr(chat_subscriptions, "_zone", lambda: "UTC")
    digest_time = datetime.fromtimestamp(clock[0] + 3 * 3600, timezone.utc).strftime("%H:%M")
    chat_call_feed.handle(owner, f"/feed digest at {digest_time}")
    chat_call_feed.handle(owner, "/feed digest only")
    # Establish the existing disclosure receipt; no bypass of consent at projection.
    with store.transaction() as db:
        call_feed_actions.stage_reply(db, owner, "intro", "notice", clock[0])
        assert call_feed_actions.check_reply(db, owner, "intro", delivered=True)
    snapshot = (
        {
            "stage_events": {
                "v": 1,
                "events": {},
                "transfer": {
                    "observations": [
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "requested",
                        },
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "failed",
                            "outcome": "unanswered",
                            "source": "asterisk",
                        },
                    ]
                },
            }
        }
        if kind == "unanswered_transfer"
        else {}
    )
    saved = CallRecord(
        call_id="native-fixture",
        routing_method="ai_agent",
        context_name="desk",
        caller_name="Private Caller Canary",
        start_time=datetime.fromtimestamp(clock[0] - 20, timezone.utc),
        end_time=datetime.fromtimestamp(clock[0] - 10, timezone.utc),
        diagnostics_snapshot=snapshot,
    )
    pending = None
    if kind == "callback_requested":
        pending = callback_requests.queued(
            SimpleNamespace(
                call_id=saved.call_id, history_record_id=saved.id, context_name="desk"
            ),
            {"reason": "Private request canary"},
        )
    history = CallHistoryStore(str(tmp_path / "native.db"))
    assert await history.save(saved, callback_request=pending)
    key = evaluator._key()

    def tick():
        batch, _ = sources._history(float(clock[0]), [{"slug": "desk"}], key)
        evaluator.apply(sources.Batch(batch), now=float(clock[0]))

    tick()
    assert not await alerts.list_alerts(
        include_calls=True
    ), "historical events are not live Home incidents"
    claim = await claim_one()
    opened = await exchange("attempt", receipt=claim["receipt"])
    assert opened["destination"] == "owner" and "Private" not in str(opened)
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    clock[0] += 601
    task = call_notes.list_notes(principal, saved.id)["notes"][0]
    assert call_notes.open_followups(principal, include_types=True)["total"] == 1
    complete = call_notes.edit_note(
        principal,
        saved.id,
        task["id"],
        task["version"],
        {
            "done": True,
            **({"kind": "follow_up"} if kind == "callback_requested" else {}),
        },
    )["notes"][0]
    assert complete["done_by"] == "second-admin"
    tick()
    tick()
    assert call_notes.open_followups(principal, include_types=True)["total"] == 0
    claim = await claim_one()
    completed = await exchange("attempt", receipt=claim["receipt"])
    assert completed["destination"] == "owner"
    assert "Follow-up completed by second-admin" in completed["text"]
    assert "answered" not in completed["text"].lower() and "Private" not in str(
        completed
    )
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    assert await exchange("list") == {"items": []}
    # Reopen is genuine open work in the digest, not a second historical event.
    call_notes.edit_note(
        principal, saved.id, task["id"], complete["version"], {"done": False}
    )
    tick()
    assert call_notes.open_followups(principal)["total"] == 1
    assert [t["phase"] for t in evaluator.transitions()] == ["opened", "resolved"]
    assert await exchange("list") == {"items": []}


@pytest.mark.asyncio
async def test_old_unanswered_pending_daily_due_is_delivered_to_owner(
    site, tmp_path, monkeypatch
):
    from services import (
        chat_call_feed,
        chat_subscriptions,
        chat_daily_health as daily,
        chat_alert_settings as settings,
    )
    from services.principal import Principal

    store, admin, viewer = site
    owner = link(admin, "telegram", "owner")
    link(viewer, "telegram", "reader")
    now = int(chat_call_feed.settings(owner).started_at) + 30
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "daily.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(daily, "scope_current", lambda _: True)
    chat_call_feed.handle(owner, "/feed digest only")
    snapshot = {
        "stage_events": {
            "v": 1,
            "events": {},
            "transfer": {
                "observations": [
                    {"kind": "attended_transfer", "attempt": 1, "state": "requested"},
                    {
                        "kind": "attended_transfer",
                        "attempt": 1,
                        "state": "failed",
                        "outcome": "unanswered",
                        "source": "engine",
                    },
                ]
            },
        }
    }
    saved = CallRecord(
        call_id="old-unanswered",
        routing_method="ai_agent",
        context_name="desk",
        start_time=datetime.fromtimestamp(now - 1000, timezone.utc),
        end_time=datetime.fromtimestamp(now - 900, timezone.utc),
        diagnostics_snapshot=snapshot,
    )
    assert await CallHistoryStore(str(tmp_path / "daily.db")).save(saved)
    key = evaluator._key()
    old, _ = sources._history(float(now - 601), [{"slug": "desk"}], key)
    evaluator.apply(sources.Batch(old), now=float(now - 601))
    policy = settings.read()
    version = policy.pop("version")
    policy["enabled"]["daily_all_is_well"] = True
    policy["daily_time"] = datetime.fromtimestamp(now, timezone.utc).strftime("%H:%M")
    settings.configure(
        policy,
        expected=version,
        actor=Principal("user", admin.id, admin.username, admin.capabilities, True),
    )
    readings = daily.Readings(float(now), "opaque", tuple(sorted(daily.CHECKS)))
    evaluator.apply(
        sources.Batch((), daily=readings), now=float(now), policy=settings.read()
    )
    now += 1  # The emitter records its actual cycle-finish instant, after the integer bot clock.
    claim = await claim_one()
    sent = await exchange("attempt", receipt=claim["receipt"])
    assert sent["destination"] == "owner" and "Daily checks passed" in sent["text"]
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    assert await exchange("list") == {"items": []}
    with sqlite3.connect(tmp_path / "daily.db") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM call_notes WHERE follow_up=1 AND done=0"
            ).fetchone()[0]
            == 1
        )


def test_legacy_reconciliation_is_scheduled_writer_not_history_read_side_effect(notes):
    import json
    from uuid import uuid4

    _, _, _, path, _ = notes
    now = time.time()
    record_id = str(uuid4())
    snapshot = {
        "stage_events": {
            "v": 1,
            "events": {},
            "transfer": {
                "observations": [
                    {"kind": "attended_transfer", "attempt": 1, "state": "requested"},
                    {
                        "kind": "attended_transfer",
                        "attempt": 1,
                        "state": "failed",
                        "outcome": "unanswered",
                        "source": "engine",
                    },
                ]
            },
        }
    }
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO call_records(id,call_id,routing_method,start_time,end_time,diagnostics_snapshot) VALUES(?,?,?,?,?,?)",
            (
                record_id,
                "legacy-fixture",
                "ai_agent",
                datetime.fromtimestamp(now - 1000, timezone.utc).isoformat(),
                datetime.fromtimestamp(now - 900, timezone.utc).isoformat(),
                json.dumps(snapshot),
            ),
        )
    key = evaluator._key()
    sources._history(now, [], key)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0
    evaluator.reconcile_history()
    evaluator.reconcile_history()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 1
    batch, _ = sources._history(now, [], key)
    assert len([o for o in batch if o.driver == "history_transfer"]) == 1


@pytest.mark.parametrize(
    "stamp", [None, "2026-01-01", "2999-01-01T00:00:00+00:00", "invalid"]
)
def test_ambiguous_or_future_completion_time_never_means_complete(stamp):
    assert (
        sources.completion_state(
            {
                "follow_up": 1,
                "kind": "follow_up",
                "done": 1,
                "done_at": stamp,
                "done_by": "Operator",
                "done_by_id": "fixture",
            },
            time.time(),
        )
        is None
    )


def test_legacy_resolved_notice_without_completion_provenance_does_not_invent_author_or_completion():
    from services import chat_operator_notices as notices

    text = notices.text(
        {
            "notice": {
                "alert_kind": "callback_requested",
                "phase": "resolved",
                "at": 100.0,
            }
        }
    )
    assert "completion details are unavailable" in text
    assert "Follow-up completed" not in text and "answered" not in text

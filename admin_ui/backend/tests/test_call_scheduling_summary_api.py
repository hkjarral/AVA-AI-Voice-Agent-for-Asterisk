"""B7: campaign summary and combined lead filters for the Call scheduling page."""

from datetime import datetime, timezone
import itertools
import sqlite3
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import outbound
from src.core.outbound_store import OutboundStore


# 2026-11-27 05:30 UTC is 2026-11-26 22:30 in America/Phoenix (UTC-7, no DST).
NOW = datetime(2026, 11, 27, 5, 30, tzinfo=timezone.utc)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "outbound.db")
    store = OutboundStore(db_path)
    monkeypatch.setattr(outbound, "_get_outbound_store", lambda: store)
    monkeypatch.setattr(outbound, "_utcnow", lambda: NOW)
    app = FastAPI()
    app.include_router(outbound.router, prefix="/api")
    return TestClient(app), store, db_path


def _campaign(store, *, status="running", start="09:00", end="23:00", tz="America/Phoenix"):
    import asyncio

    campaign = asyncio.run(store.create_campaign({
        "name": "Synthetic campaign",
        "timezone": tz,
        "daily_window_start_local": start,
        "daily_window_end_local": end,
    }))
    with sqlite3.connect(store._db_path) as conn:
        conn.execute("UPDATE outbound_campaigns SET status=? WHERE id=?", (status, campaign["id"]))
    return campaign["id"]


# 202-555-0100..0199 is the reserved fictional range.
_SEQ = itertools.cycle(range(100, 200))


def _lead(db_path, campaign_id, *, state="pending", name="lead", created="2026-11-20T00:00:00+00:00",
          updated=None, last_outcome=None):
    lead_id = str(uuid.uuid4())
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO outbound_leads (id, campaign_id, name, phone_number, state, last_outcome,"
            " created_at_utc, updated_at_utc) VALUES (?,?,?,?,?,?,?,?)",
            (lead_id, campaign_id, name, f"+1202555{next(_SEQ):04d}", state, last_outcome,
             created, updated or created),
        )
    return lead_id


def _attempt(db_path, campaign_id, lead_id, started, outcome=None):
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO outbound_attempts (id, campaign_id, lead_id, started_at_utc, outcome)"
            " VALUES (?,?,?,?,?)",
            (str(uuid.uuid4()), campaign_id, lead_id, started, outcome),
        )


def test_summary_counts_today_in_campaign_timezone_across_utc_midnight(env):
    client, store, db = env
    cid = _campaign(store)
    lead = _lead(db, cid, state="completed")
    # Today in Phoenix is 2026-11-26 07:00Z .. 2026-11-27 07:00Z.
    _attempt(db, cid, lead, "2026-11-26T08:00:00+00:00", "answered_human")
    _attempt(db, cid, lead, "2026-11-27T01:00:00+00:00", "voicemail_dropped")
    _attempt(db, cid, lead, "2026-11-27T02:00:00+00:00", "busy")
    _attempt(db, cid, lead, "2026-11-27T03:00:00+00:00", "transferred")
    _attempt(db, cid, lead, "2026-11-27T05:29:00+00:00")  # in flight: dialed only
    _attempt(db, cid, lead, "2026-11-26T06:00:00+00:00", "error")  # yesterday local
    _lead(db, cid, state="pending")
    _lead(db, cid, state="pending")
    _lead(db, cid, state="leased")
    _lead(db, cid, state="dialing")
    _lead(db, cid, state="canceled")  # ignored by the operator: done
    _lead(db, cid, state="failed", last_outcome="error")

    body = client.get(f"/api/outbound/campaigns/{cid}/summary").json()

    assert body["timezone"] == "America/Phoenix"
    assert body["status"] == "running"
    assert body["generated_at"] == NOW.isoformat()
    assert body["today"] == {"dialed": 5, "reached": 2, "voicemail": 1, "failed": 1}
    assert body["totals"] == {
        "leads_total": 7, "pending": 2, "leased": 1, "in_call": 1, "done": 2, "attention": 1,
    }
    assert body["attention"] == {
        "total": 1, "by_category": {"unreachable": 0, "dial_error": 1, "consent_declined": 0},
    }


def test_summary_attention_categories_follow_lead_state_and_last_outcome(env):
    client, store, db = env
    cid = _campaign(store)
    for outcome in ("busy", "no_answer", "congestion", "chanunavail"):
        _lead(db, cid, state="failed", last_outcome=outcome)
    _lead(db, cid, state="failed", last_outcome="error")
    _lead(db, cid, state="failed", last_outcome="canceled")
    _lead(db, cid, state="failed")
    _lead(db, cid, state="canceled", last_outcome="consent_denied")
    _lead(db, cid, state="canceled", last_outcome="consent_timeout")
    _lead(db, cid, state="canceled", last_outcome="busy")  # failed, then ignored: done
    _lead(db, cid, state="completed", last_outcome="busy")

    body = client.get(f"/api/outbound/campaigns/{cid}/summary").json()

    assert body["attention"] == {
        "total": 9, "by_category": {"unreachable": 4, "dial_error": 3, "consent_declined": 2},
    }
    assert body["totals"]["done"] == 2
    # The lead list's attention filter applies the same predicate.
    listed = client.get(f"/api/outbound/campaigns/{cid}/leads", params={"attention": "true"}).json()
    assert listed["total"] == 9


def test_global_summary_sums_running_campaigns_in_their_own_timezones(env):
    client, store, db = env
    phoenix = _campaign(store, tz="America/Phoenix")
    tokyo = _campaign(store, tz="Asia/Tokyo")
    paused = _campaign(store, status="paused")
    p_lead = _lead(db, phoenix, state="pending")
    t_lead = _lead(db, tokyo, state="in_progress")
    _lead(db, tokyo, state="failed", last_outcome="busy")
    _lead(db, paused, state="pending")
    # Tokyo day is 2026-11-26 15:00Z .. 2026-11-27 15:00Z; Phoenix day starts 07:00Z on the 26th.
    _attempt(db, phoenix, p_lead, "2026-11-26T08:00:00+00:00", "no_answer")  # Phoenix today
    _attempt(db, tokyo, t_lead, "2026-11-26T08:00:00+00:00", "answered_human")  # Tokyo yesterday
    _attempt(db, tokyo, t_lead, "2026-11-27T05:00:00+00:00", "answered_human")  # Tokyo today
    _attempt(db, paused, p_lead, "2026-11-27T05:10:00+00:00", "busy")  # not running

    body = client.get("/api/outbound/summary").json()

    assert body["generated_at"] == NOW.isoformat()
    assert body["campaigns_active"] == 2
    assert {key: body[key] for key in ("leads_total", "pending", "leased", "in_call", "done", "attention")} == {
        "leads_total": 3, "pending": 1, "leased": 0, "in_call": 1, "done": 0, "attention": 1,
    }
    assert body["attention_by_category"] == {"unreachable": 1, "dial_error": 0, "consent_declined": 0}
    assert body["today"] == {"dialed": 2, "reached": 1, "voicemail": 0, "failed": 1}
    assert body["pace_per_hour"] == 1.0
    # Phoenix 09:00-23:00 is open at 22:30 local.
    assert body["next_window_starts_at"] is None


def test_global_summary_next_window_when_every_running_window_is_closed(env):
    client, store, db = env
    _campaign(store, start="09:00", end="17:00")
    _campaign(store, start="10:00", end="17:00")
    _campaign(store, status="paused", start="22:00", end="23:00")  # open, but not dialing
    body = client.get("/api/outbound/summary").json()
    # 09:00 Phoenix on 2026-11-27 is 16:00 UTC.
    assert body["next_window_starts_at"] == "2026-11-27T16:00:00+00:00"


def test_global_summary_with_nothing_running(env):
    client, store, _ = env
    _campaign(store, status="paused")
    body = client.get("/api/outbound/summary").json()
    assert body["campaigns_active"] == 0 and body["leads_total"] == 0
    assert body["pace_per_hour"] == 0.0 and body["next_window_starts_at"] is None


def test_summary_pace_in_window_running_campaign(env):
    client, store, db = env
    cid = _campaign(store)
    lead = _lead(db, cid)
    _attempt(db, cid, lead, "2026-11-27T04:00:00+00:00", "no_answer")  # older than 60 min
    _attempt(db, cid, lead, "2026-11-27T05:00:00+00:00", "no_answer")
    _attempt(db, cid, lead, "2026-11-27T05:29:58+00:00")  # in flight

    pace = client.get(f"/api/outbound/campaigns/{cid}/summary").json()["pace"]

    assert pace["per_hour"] == 2.0
    assert pace["window"] == "09:00–23:00"
    assert pace["in_window_now"] is True
    assert pace["remaining_window_minutes"] == 30
    assert pace["next_window_starts_at"] is None
    # Last attempt + 5 s minimum interval is later than now.
    assert pace["next_dial_at"] == "2026-11-27T05:30:03+00:00"


def test_summary_next_dial_is_now_when_interval_elapsed(env):
    client, store, db = env
    cid = _campaign(store)
    _lead(db, cid)
    pace = client.get(f"/api/outbound/campaigns/{cid}/summary").json()["pace"]
    assert pace["per_hour"] == 0.0
    assert pace["next_dial_at"] == NOW.isoformat()


def test_summary_outside_window_has_no_next_dial(env):
    client, store, db = env
    cid = _campaign(store, start="09:00", end="17:00")
    _lead(db, cid)
    pace = client.get(f"/api/outbound/campaigns/{cid}/summary").json()["pace"]
    assert pace["in_window_now"] is False
    assert pace["next_dial_at"] is None
    assert pace["remaining_window_minutes"] == 0
    assert pace["next_window_starts_at"] == "2026-11-27T16:00:00+00:00"


@pytest.mark.parametrize("status", ["paused", "stopped", "archived", "draft"])
def test_summary_paused_or_completed_campaign_has_no_next_dial(env, status):
    client, store, db = env
    cid = _campaign(store, status=status)
    _lead(db, cid)
    pace = client.get(f"/api/outbound/campaigns/{cid}/summary").json()["pace"]
    assert pace["in_window_now"] is True
    assert pace["next_dial_at"] is None


def test_summary_running_campaign_without_pending_leads_has_no_next_dial(env):
    client, store, db = env
    cid = _campaign(store)
    _lead(db, cid, state="completed")
    assert client.get(f"/api/outbound/campaigns/{cid}/summary").json()["pace"]["next_dial_at"] is None


def test_summary_cross_midnight_window(env):
    client, store, db = env
    cid = _campaign(store, start="20:00", end="02:00")
    _lead(db, cid)
    pace = client.get(f"/api/outbound/campaigns/{cid}/summary").json()["pace"]
    assert pace["in_window_now"] is True
    assert pace["remaining_window_minutes"] == 210


def test_summary_unknown_campaign_is_404(env):
    client, _, _ = env
    assert client.get("/api/outbound/campaigns/missing/summary").status_code == 404


def test_leads_accept_repeated_state_last_outcome_and_attention_with_search_and_paging(env):
    client, store, db = env
    cid = _campaign(store)
    t = iter(f"2026-11-20T00:00:0{i}+00:00" for i in range(10))
    a = _lead(db, cid, state="pending", name="alpha one", created=next(t))
    b = _lead(db, cid, state="failed", name="alpha two", last_outcome="busy", created=next(t))
    c = _lead(db, cid, state="failed", name="beta", last_outcome="error", created=next(t))
    d = _lead(db, cid, state="completed", name="alpha three", last_outcome="voicemail_dropped", created=next(t))
    e = _lead(db, cid, state="failed", name="alpha four", last_outcome="error", created=next(t))
    f = _lead(db, cid, state="canceled", name="alpha five", last_outcome="consent_denied", created=next(t))
    _lead(db, cid, state="canceled", name="alpha six", created=next(t))  # ignored: not attention
    path = f"/api/outbound/campaigns/{cid}/leads"

    multi = client.get(path, params=[("state", "pending"), ("state", "failed"), ("q", "alpha")]).json()
    assert {row["id"] for row in multi["leads"]} == {a, b, e}
    assert multi["total"] == 3

    by_outcome = client.get(path, params=[("state", "failed"), ("last_outcome", "error")]).json()
    assert {row["id"] for row in by_outcome["leads"]} == {c, e}

    paged = client.get(path, params=[
        ("state", "failed"), ("state", "completed"), ("last_outcome", "error"),
        ("last_outcome", "voicemail_dropped"), ("q", "alpha"), ("page_size", "1"), ("page", "2"),
    ]).json()
    # Newest first: e, then d.
    assert paged["total"] == 2 and paged["total_pages"] == 2 and paged["page"] == 2
    assert [row["id"] for row in paged["leads"]] == [d]

    attention = client.get(path, params={"attention": "true", "q": "alpha", "page_size": "2"}).json()
    assert attention["total"] == 3 and attention["total_pages"] == 2
    assert [row["id"] for row in attention["leads"]] == [f, e]
    combined = client.get(path, params=[("attention", "true"), ("last_outcome", "busy")]).json()
    assert [row["id"] for row in combined["leads"]] == [b]

    single = client.get(path, params={"state": "pending"}).json()
    assert [row["id"] for row in single["leads"]] == [a]
    assert single["total"] == 1
    assert set(single["leads"][0]) >= {"last_outcome_attempt", "custom_vars", "state"}

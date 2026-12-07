from datetime import datetime, timezone
import sqlite3
from unittest.mock import AsyncMock

import pytest

from services.chat_authority import ChatPrincipal
from services.principal import Principal

NOW = 1_700_000_000
CANARY = "The synthetic photo album arrived"


def person(*, audience="direct", content=True, admin=False, config=True):
    caps = {"calls.read"}
    if config:
        caps.add("config.read")
    if content:
        caps.add("calls.content")
    owner = Principal("user", "owner", "operator", frozenset(caps), admin)
    return ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        owner.capabilities,
        False,
        owner,
        "telegram",
        "user",
        None if audience == "direct" else "group",
        audience,
    )


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


@pytest.fixture
def stores(tmp_path, monkeypatch):
    import json
    from services import alerts, accounts
    from src.core.call_history import CallHistoryStore

    history, account, alert = [tmp_path / name for name in ("calls.db", "accounts.db", "alerts.db")]
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(history))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(accounts, "account_db_path", lambda: account)
    monkeypatch.setattr(alerts, "_path", lambda: alert)
    CallHistoryStore(str(history))
    with sqlite3.connect(history) as db:
        for n, (agent, outcome, method, stamp) in enumerate(
            [
                ("desk", "failed", "agent", NOW - 2),
                ("desk", "transferred", "agent", NOW),
                ("desk", "failed", "agent", NOW),
                ("other", "failed", "agent", NOW + 1),
                ("desk", "error", "system_phone", NOW + 2),
                ("desk", "completed", "agent", NOW + 3),
            ]
        ):
            db.execute(
                """INSERT INTO call_records(id,call_id,context_name,outcome,routing_method,start_time,
                end_time, duration_seconds, conversation_history,caller_name) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    str(n),
                    "fixture-" + str(n),
                    agent,
                    outcome,
                    method,
                    iso(NOW - 7000),
                    iso(stamp),
                    125,
                    json.dumps([{"role": "user", "content": CANARY}]),
                    "Private name",
                ),
            )
    with alerts._db() as db:
        for i, (kind, state, first_seen) in enumerate(
            [
                ("agent_failing", "open", NOW - 2),
                ("provider_down", "open", NOW),
                ("service_restarted", "open", NOW - 86401),
                ("history_gap", "acknowledged", NOW + 1),
            ]
        ):
            db.execute(
                """INSERT INTO alerts(id,kind,subject,severity,summary,detail,first_seen,last_seen,state)
                          VALUES(?,?,?,?,?,?,?,?,?)""",
                (str(i), kind, CANARY, "danger", CANARY, CANARY, first_seen, first_seen, state),
            )
    with sqlite3.connect(account) as db:
        db.execute("""CREATE TABLE assistant_actions(id INTEGER PRIMARY KEY, at TEXT, account_id TEXT,
            channel TEXT,kind TEXT,result TEXT,revision INTEGER,message_text TEXT)""")
        for i, (owner, result, at) in enumerate(
            [("other", "approved", NOW + 1), ("owner", "approved", NOW + 2), ("other", "rejected", NOW + 3)]
        ):
            db.execute(
                "INSERT INTO assistant_actions VALUES(?,?,?,?,?,?,?,?)",
                (i, iso(at), owner, "telegram", "approval", result, 40 + i, CANARY),
            )
    return history, account, alert


@pytest.mark.asyncio
async def test_finishes_not_starts_scoped_agent_outcome_and_counts_only_group(stores):
    from services import chat_report_events as events

    actor = person(audience="counts", content=True)
    spec = {"kind": "after_call", "agent": "desk", "outcome": "failed"}
    with sqlite3.connect(stores[1]) as db:
        assert events.latest_event(db, actor, spec, after=NOW - 5, now=NOW + 2) == NOW
        assert events.latest_event(db, actor, spec, after=NOW, now=NOW + 2) is None
        assert events.latest_event(db, actor, dict(spec, agent="other"), after=NOW, now=NOW + 2) == NOW + 1
    text = await events.project_event(actor, spec, after=NOW - 5, occurrence=NOW)
    assert (
        "2" in text
        and "failed" in text
        and all(v not in text for v in (CANARY, "desk", "Private name", "fixture-"))
    )
    assert await events.project_event(actor, spec, after=NOW, occurrence=NOW + 2) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "audience,content,visible",
    [
        ("direct", False, False),
        ("direct", True, True),
        ("call_content", False, False),
        ("call_content", True, True),
        ("counts", True, False),
    ],
)
async def test_transcript_requires_both_grant_and_room_permission(stores, audience, content, visible):
    from services import chat_report_events as events

    text = await events.project_event(
        person(audience=audience, content=content),
        {"kind": "after_call", "outcome": "transferred"},
        after=NOW - 1,
        occurrence=NOW,
    )
    assert text and (CANARY in text) == visible
    assert "Private name" not in text


@pytest.mark.asyncio
async def test_open_alerts_freshness_and_other_admin_activity(stores):
    from services import chat_report_events as events, alerts
    from unittest.mock import patch

    spec = {"kind": "alert"}
    with sqlite3.connect(stores[1]) as db, patch.object(alerts, "_now", lambda: NOW + 5):
        assert events.latest_event(db, person(admin=True), spec, after=NOW - 5, now=NOW + 5) == NOW + 1
        assert events.latest_event(db, person(admin=False), spec, after=NOW - 5, now=NOW + 5) == NOW
        assert (
            events.latest_event(db, person(admin=True, audience="counts"), spec, after=NOW - 5, now=NOW + 5)
            is None
        )
        assert events.latest_event(db, person(config=False), spec, after=NOW - 5, now=NOW + 5) is None
        text = await events.project_event(person(admin=True), spec, after=NOW, occurrence=NOW + 1)
        assert "40" in text and CANARY not in text
        assert await events.project_event(person(), spec, after=NOW, occurrence=NOW + 1) is None
        assert CANARY not in await events.project_event(person(), spec, after=NOW - 3, occurrence=NOW)
        with sqlite3.connect(stores[2]) as alerts_db:
            alerts_db.execute("UPDATE alerts SET state='acknowledged' WHERE kind='provider_down'")
        assert await events.project_event(person(), spec, after=NOW - 1, occurrence=NOW) is None


@pytest.mark.asyncio
async def test_narrative_uses_opted_in_model_with_fixed_capped_candidates_and_no_call_text(
    stores, monkeypatch
):
    from services import chat_report_events as events
    from assistant import runtime
    from types import SimpleNamespace

    actor = person(content=True)
    acquire, release = lambda _: "slot", lambda _: None
    monkeypatch.setattr(runtime, "AskLimits", lambda: SimpleNamespace(acquire=acquire, release=release))
    model = AsyncMock(
        return_value={
            "provider": "fixture",
            "model": "offline",
            "message": {"role": "assistant", "content": "1", "tool_calls": []},
        }
    )
    monkeypatch.setattr(runtime, "_complete", model)
    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": False})
    assert await events.report_narrative(actor, NOW - 7001, NOW + 4) is None
    model.assert_not_awaited()
    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": True, "provider": "fixture"})
    text = await events.report_narrative(actor, NOW - 7001, NOW + 4)
    assert text and ("failed" in text or "transferred" in text)
    arg = model.await_args.args[0]
    assert (
        arg["tools"] == []
        and CANARY not in str(arg)
        and "Private name" not in str(arg)
        and "fixture-" not in str(arg)
    )
    model.return_value["message"]["content"] = CANARY
    assert await events.report_narrative(actor, NOW - 7001, NOW + 4) is None
    assert await events.report_narrative(person(audience="counts", content=False), NOW - 5, NOW + 4) is None


def test_end_time_index_used_after_upgrade_and_fresh_setup(stores):
    from src.core import call_history as history

    path = stores[0]
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX idx_call_records_end_second")
        db.execute("DELETE FROM schema_migrations WHERE version>=7")
        db.execute(
            "INSERT INTO call_records(id,call_id,start_time,end_time) VALUES('legacy','legacy',?,?)",
            (iso(NOW - 1000), "not-a-date"),
        )
    assert history.CallHistoryStore(str(path))._initialized
    with sqlite3.connect(path) as db:
        sql = f"SELECT MAX({history.CALL_END_SECOND}) FROM call_records WHERE {history.CALL_END_SECOND}>? AND {history.CALL_END_SECOND}<=?"
        plan = " ".join(str(r) for r in db.execute("EXPLAIN QUERY PLAN " + sql, (NOW - 1, NOW)))
        assert "idx_call_records_end_second" in plan and "SEARCH" in plan
        assert db.execute(sql, (NOW - 1, NOW)).fetchone()[0] == NOW


@pytest.mark.asyncio
async def test_fractional_offset_and_sensitive_mirrors_are_projected_from_original_row(stores):
    import json
    from datetime import timedelta
    from services import chat_report_events as events

    secret = "mirror-value-synthetic"
    offset = datetime.fromtimestamp(NOW, timezone(timedelta(hours=-3, minutes=-30))).replace(
        microsecond=985000
    )
    with sqlite3.connect(stores[0]) as db:
        db.execute(
            """UPDATE call_records SET end_time=?,call_metadata=?,conversation_history=?
            WHERE id='1'""",
            (
                offset.isoformat(),
                json.dumps({"api_key": secret}),
                json.dumps(
                    [{"role": "assistant", "content": "The status is ready " + secret + " @everyone"}]
                ),
            ),
        )
    actor = person()
    spec = {"kind": "after_call", "outcome": "transferred"}
    with sqlite3.connect(stores[1]) as db:
        assert events.latest_event(db, actor, spec, after=NOW - 1, now=NOW + 1) == NOW
    text = await events.project_event(actor, spec, after=NOW - 1, occurrence=NOW)
    assert "The status is ready" in text and secret not in text and "@everyone" not in text


def test_open_second_is_not_consumed_before_its_other_calls_can_commit(stores):
    from services import chat_report_events as events

    with sqlite3.connect(stores[1]) as db:
        assert (
            events.latest_event(
                db, person(), {"kind": "after_call", "outcome": "transferred"}, after=NOW - 1, now=NOW
            )
            is None
        )
        assert (
            events.latest_event(
                db, person(), {"kind": "after_call", "outcome": "transferred"}, after=NOW - 1, now=NOW + 1
            )
            == NOW
        )


@pytest.mark.asyncio
async def test_scheduled_stats_use_exact_window_and_safe_agent_buckets(stores, monkeypatch):
    from services import chat_subscriptions as reports, agent_writes
    from assistant.tools import calls
    from src.core import call_history
    from contextlib import contextmanager, closing

    monkeypatch.setattr(call_history, "_call_history_store", None)

    @contextmanager
    def roster():
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE agents(slug TEXT PRIMARY KEY)")
            db.execute("INSERT INTO agents VALUES('desk')")
            yield db

    monkeypatch.setattr(agent_writes, "_agent_reader", roster)
    start, end = [datetime.fromtimestamp(n, timezone.utc) for n in (NOW - 7001, NOW)]
    with sqlite3.connect(stores[0]) as db:
        db.execute("UPDATE call_records SET context_name='unverified-note' WHERE context_name='other'")
    for actor, expected in [
        (person(), "desk"),
        (person(audience="counts", content=False), "Agent 1"),
        (person(audience="call_content", content=False), "Agent 1"),
    ]:
        got = await calls.call_stats_window(actor, start, end, by_agent=True)
        assert got["total"] == 5 and got["failed"] == 3
        assert sum(item["calls"] for item in got["by_agent"]) == 5
        assert next(item for item in got["by_agent"] if item["agent"] == expected)["calls"] == 4
        assert "unverified-note" not in repr(got)
        if actor.audience == "counts":
            assert "desk" not in repr(got)
        monkeypatch.setattr(reports, "_zone", lambda: "UTC")
        text = await reports._report_text(actor, NOW)
        assert expected in text and "unverified-note" not in text


@pytest.mark.asyncio
async def test_report_keeps_eight_aggregate_buckets_and_counts_every_call(stores, monkeypatch):
    from services import agent_writes
    from assistant.tools import calls
    from src.core import call_history
    from contextlib import contextmanager, closing

    labels = [f"queue-{letter}" for letter in "abcdefghij"]
    hidden = "token-synthetic-label"

    @contextmanager
    def roster():
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE agents(slug TEXT)")
            db.executemany("INSERT INTO agents VALUES(?)", [(name,) for name in [hidden, *labels]])
            yield db

    monkeypatch.setattr(agent_writes, "_agent_reader", roster)
    monkeypatch.setattr(call_history, "_call_history_store", None)
    with sqlite3.connect(stores[0]) as db:
        db.execute("DELETE FROM call_records")
        for i, name in enumerate([hidden] * 3 + labels):
            db.execute(
                """INSERT INTO call_records(id,call_id,context_name,start_time,end_time,outcome)
                VALUES(?,?,?,?,?,?)""",
                (str(i), f"record-{i}", name, iso(NOW - 10), iso(NOW-1), "completed"),
            )
    got = await calls.call_stats_window(
        person(),
        datetime.fromtimestamp(NOW - 20, timezone.utc),
        datetime.fromtimestamp(NOW, timezone.utc),
        by_agent=True,
    )
    assert got["by_agent"] == [{"agent": name, "calls": 1} for name in labels[:7]] + [
        {"agent": "Other or unassigned", "calls": 6}
    ]
    assert got["total"] == 13 and hidden not in repr(got)

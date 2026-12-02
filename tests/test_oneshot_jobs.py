from concurrent.futures import ThreadPoolExecutor
import sqlite3
import pytest

from src.core import (
    oneshot_jobs as jobs,
    oneshot_controls as controls,
    oneshot_content as content,
)
from tests.test_oneshot_content import agent


@pytest.fixture
def site(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setattr(jobs, "_clock", lambda: 1_800_000_000)
    with sqlite3.connect(path) as db:
        controls.create_tables(db)
        jobs.create_tables(db)
        db.execute(
            "UPDATE chat_calling_settings SET window_start='00:00',window_end='23:59',outbound_agent_slug='updates'"
        )
    row = agent()
    monkeypatch.setattr(
        jobs, "agent_row", lambda slug: dict(row) if slug == "updates" else None
    )
    draft = jobs.create_draft(
        "account",
        "binding",
        "updates",
        content.CallContent(
            number="2025550123",
            recipient="Example",
            message="The parcel arrived.",
            greeting="Hello.",
            prompt="Help.",
        ),
    )
    return path, row, draft


def test_duplicate_approval_and_engine_poll_cannot_originate_twice(site):
    path, _, d = site

    def approve(_):
        return jobs.authorize(
            d["job_id"], "account", "binding", d["version"], d["content_hash"]
        )

    with ThreadPoolExecutor(2) as pool:
        first, replay = list(pool.map(approve, range(2)))
    assert replay["attempt_id"] == first["attempt_id"]
    ident = first["attempt_id"]
    assert [r["attempt_id"] for r in jobs.pending_dispatches()] == [ident]
    with ThreadPoolExecutor(2) as pool:
        claims = list(pool.map(jobs.claim_dispatch, [ident, ident]))
    assert sum(bool(c) for c in claims) == 1
    assert not jobs.pending_dispatches()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT sum(used) FROM chat_calling_usage").fetchone()[0] == 1
    jobs.mark_unknown(ident)
    jobs.reconcile()
    assert not jobs.claim_dispatch(ident)
    assert jobs.get(d["job_id"])["state"] == "dispatch_unknown"


def test_policy_or_agent_changes_after_approval_never_reach_engine(site):
    path, row, d = site
    attempt = jobs.authorize(
        d["job_id"], "account", "binding", d["version"], d["content_hash"]
    )["attempt_id"]
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO chat_calling_dnc VALUES(?,?)", ("12025550123", "now"))
    assert jobs.claim_dispatch(attempt) is None
    assert jobs.get(d["job_id"])["state"] == "failed"


def test_edit_invalidate_old_card_and_private_data_expires(site, monkeypatch):
    _, _, d = site
    revised = jobs.edit(
        d["job_id"],
        "account",
        "binding",
        d["version"],
        d["content_hash"],
        {"message": "New wording"},
    )
    with pytest.raises(ValueError):
        jobs.authorize(
            d["job_id"], "account", "binding", d["version"], d["content_hash"]
        )
    assert revised["version"] == 2
    with pytest.raises(ValueError):
        jobs.cancel(
            d["job_id"], "other", "binding", revised["version"], revised["content_hash"]
        )
    jobs.cancel(
        d["job_id"], "account", "binding", revised["version"], revised["content_hash"]
    )
    monkeypatch.setattr(jobs, "_clock", lambda: 1_800_000_000 + 8 * 86400)
    jobs.reconcile()
    assert jobs.get(d["job_id"])["content"] is None


def test_stale_running_observation_cannot_displace_an_active_attempt(site, monkeypatch):
    _, _, draft = site
    identity = jobs.authorize(
        draft["job_id"], "account", "binding", 1, draft["content_hash"]
    )["attempt_id"]
    assert jobs.claim_dispatch(identity)
    jobs.mark_running(identity)
    jobs.mark_unknown(identity, after_deadline=True)
    assert jobs.get(draft["job_id"])["state"] == "running"
    monkeypatch.setattr(jobs, "_clock", lambda: 1_800_001_000)
    assert jobs.recovery_attempts()[0]["attempt_id"] == identity
    jobs.mark_unknown(identity, after_deadline=True)
    assert jobs.get(draft["job_id"])["state"] == "dispatch_unknown"


def test_bot_restart_with_unclaimed_approval_requires_fresh_version(site):
    _, _, d = site
    old = jobs.authorize(d["job_id"], "account", "binding", 1, d["content_hash"])
    jobs.reset_unclaimed("binding")
    fresh = jobs.get(d["job_id"])
    assert (
        fresh["state"] == "draft"
        and fresh["version"] == 2
        and fresh["expires"] == d["expires"]
    )
    assert not jobs.claim_dispatch(old["attempt_id"])
    with pytest.raises(ValueError):
        jobs.authorize(d["job_id"], "account", "binding", 1, d["content_hash"])
    new = jobs.authorize(d["job_id"], "account", "binding", 2, fresh["content_hash"])
    assert jobs.claim_dispatch(new["attempt_id"])
    assert jobs.can_originate(new["attempt_id"])
    jobs.reset_unclaimed("binding")
    assert not jobs.can_originate(new["attempt_id"])
    assert not jobs.claim_dispatch(new["attempt_id"])


def test_different_drafts_share_one_dispatch_slot_and_keep_distinct_running_calls(site):
    from threading import Barrier

    path, _, first = site
    second = jobs.create_draft(
        "account", "binding", "updates",
        content.CallContent(number="2025550199", recipient="Example", message="A second update.", greeting="Hello.", prompt="Help."),
    )
    ready = Barrier(2)

    def authorize(draft):
        return jobs.authorize(draft["job_id"], "account", "binding", draft["version"], draft["content_hash"])

    def race(draft):
        ready.wait(timeout=5)
        try:
            return authorize(draft)["attempt_id"]
        except ValueError as exc:
            assert "Another call is being dispatched" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(race, (first, second)))
    assert outcomes.count(None) == 1
    waiting = (first, second)[outcomes.index(None)]
    winner = next(attempt for attempt in outcomes if attempt)
    assert jobs.get(waiting["job_id"])["state"] == "draft"
    assert jobs.claim_dispatch(winner)
    jobs.mark_running(winner)
    next_attempt = authorize(waiting)["attempt_id"]
    assert next_attempt != winner and jobs.claim_dispatch(next_attempt)
    jobs.mark_running(next_attempt)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM chat_oneshot_jobs WHERE state='running'").fetchone()[0] == 2
        assert db.execute("SELECT sum(used) FROM chat_calling_usage").fetchone()[0] == 2


def test_attributed_draft_reset_leaves_other_drafts_approved_and_epoch_untouched(site):
    path,_,draft=site
    with sqlite3.connect(path) as db:
        original=db.execute('SELECT * FROM chat_oneshot_jobs WHERE job_id=?',(draft['job_id'],)).fetchone()
        columns=[r[1] for r in db.execute('PRAGMA table_info(chat_oneshot_jobs)')]
        row=dict(zip(columns,original))
        for ident,state in [('b'*32,'draft'),('c'*32,'approved'),('d'*32,'dispatching')]:
            values={**row,'job_id':ident,'state':state,'attempt_id':ident if state!='draft' else None}
            db.execute('INSERT INTO chat_oneshot_jobs ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')',tuple(values[c] for c in columns))
        before=[tuple(r) for r in db.execute('SELECT * FROM chat_oneshot_jobs WHERE job_id!=? ORDER BY job_id',(draft['job_id'],))]
        epoch=[tuple(r) for r in db.execute('SELECT * FROM chat_oneshot_epochs')]
    jobs.reset_drafts('binding',[draft['job_id'],'c'*32,'d'*32])
    assert jobs.get(draft['job_id'])['version']==draft['version']+1
    with sqlite3.connect(path) as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_oneshot_jobs WHERE job_id!=? ORDER BY job_id',(draft['job_id'],))]==before
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_oneshot_epochs')]==epoch

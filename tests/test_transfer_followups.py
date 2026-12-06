"""Real History writer; no PBX, providers, or external calls."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import asyncio
import sqlite3

from src.core.call_history import CallHistoryStore, CallRecord


def transfer(attempt=1):
    return [
        {
            "kind": "attended_transfer",
            "attempt": attempt,
            "state": "requested",
            "source": "engine",
        },
        {
            "kind": "attended_transfer",
            "attempt": attempt,
            "state": "failed",
            "outcome": "unanswered",
            "source": "engine",
        },
    ]


def record(call_id="fixture", rows=None):
    return CallRecord(
        call_id=call_id,
        routing_method="ai_agent",
        context_name="desk",
        start_time=datetime.fromtimestamp(100, timezone.utc),
        end_time=datetime.fromtimestamp(120, timezone.utc),
        diagnostics_snapshot={
            "stage_events": {
                "v": 1,
                "events": {},
                "transfer": {"observations": transfer() if rows is None else rows},
            }
        },
    )


def test_writer_retries_workers_restart_exactly_one_followup_per_actual_attempt(
    tmp_path,
):
    path = tmp_path / "history.db"
    stores = [CallHistoryStore(str(path)) for _ in range(4)]
    saved = record(rows=transfer() + transfer(2))

    def save(i):
        return asyncio.run(stores[i % 4].save(saved))

    with ThreadPoolExecutor(4) as pool:
        assert all(pool.map(save, range(8)))
    assert asyncio.run(CallHistoryStore(str(path)).save(saved))
    with sqlite3.connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM call_notes WHERE follow_up=1 AND done=0"
            ).fetchone()[0]
            == 2
        )
        assert db.execute("SELECT count(*) FROM transfer_followups").fetchone()[0] == 2
        note = db.execute("SELECT id FROM call_notes LIMIT 1").fetchone()[0]
        db.execute("DELETE FROM call_notes WHERE id=?", (note,))
    assert asyncio.run(stores[0].save(saved))
    with sqlite3.connect(path) as db:
        assert (
            db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 1
        ), "deleted followup is not silently recreated"


def test_ambiguous_or_uncorrelated_failure_creates_nothing(tmp_path):
    path = tmp_path / "history.db"
    store = CallHistoryStore(str(path))
    rows = transfer() + [
        {
            "kind": "attended_transfer",
            "attempt": 1,
            "state": "answered",
            "source": "asterisk",
        }
    ]
    assert asyncio.run(store.save(record(rows=rows)))
    assert asyncio.run(store.save(record("uncorrelated", transfer()[1:])))
    assert asyncio.run(store.save(record("reversed", list(reversed(transfer())))))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0


def test_bounded_legacy_reconciliation_restart_pruning_and_old_reader_shape(tmp_path):
    import json
    from src.core import transfer_followups

    path = tmp_path / "legacy.db"
    store = CallHistoryStore(str(path))
    with sqlite3.connect(path) as db:
        for index in range(3):
            saved = record("legacy-" + str(index))
            db.execute(
                "INSERT INTO call_records(id,call_id,routing_method,start_time,end_time,diagnostics_snapshot) VALUES(?,?,?,?,?,?)",
                (
                    saved.id,
                    saved.call_id,
                    saved.routing_method,
                    saved.start_time.isoformat(),
                    saved.end_time.isoformat(),
                    json.dumps(saved.diagnostics_snapshot),
                ),
            )
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 15
        )
        transfer_followups.reconcile(db, limit=1)
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 1
    with sqlite3.connect(path) as db:
        transfer_followups.reconcile(db, limit=1)
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 2
        # The pre-existing reader/older writer columns retain their contract.
        assert (
            len(
                db.execute(
                    "SELECT record_id,author_name,text,follow_up,done FROM call_notes"
                ).fetchall()
            )
            == 2
        )
        db.execute(
            "DELETE FROM call_records WHERE id=(SELECT record_id FROM call_notes LIMIT 1)"
        )
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 1
        transfer_followups.reconcile(db, limit=1)
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 2
        assert (
            db.execute(
                "SELECT count(*) FROM transfer_followup_erased_records"
            ).fetchone()[0]
            == 1
        )


def test_optional_followup_failure_preserves_ordinary_call_record(
    tmp_path, monkeypatch
):
    from src.core import transfer_followups

    path = tmp_path / "history.db"
    store = CallHistoryStore(str(path))

    def fail(db, record_id):
        raise sqlite3.OperationalError("synthetic followup storage failure")

    monkeypatch.setattr(transfer_followups, "capture", fail)
    assert asyncio.run(store.save(record()))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM call_records").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0


def test_existing_v14_migrates_without_rewriting_ordinary_records(tmp_path):
    path = tmp_path / "upgrade.db"
    store = CallHistoryStore(str(path))
    assert asyncio.run(store.save(record(rows=[])))
    with sqlite3.connect(path) as db:
        original = db.execute(
            "SELECT id,call_id,start_time,end_time,diagnostics_snapshot FROM call_records"
        ).fetchall()
        db.execute("DROP TRIGGER prune_transfer_followups")
        for table in (
            "transfer_followups",
            "transfer_followup_cursor",
            "transfer_followup_erased_records",
        ):
            db.execute("DROP TABLE " + table)
        db.execute("DELETE FROM schema_migrations WHERE version=15")
    assert CallHistoryStore(str(path))._initialized
    with sqlite3.connect(path) as db:
        assert (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 15
        )
        assert (
            db.execute(
                "SELECT id,call_id,start_time,end_time,diagnostics_snapshot FROM call_records"
            ).fetchall()
            == original
        )

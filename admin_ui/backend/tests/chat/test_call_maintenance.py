"""Privacy expiry is driven by maintenance even when no new call/page is opened."""

import json

import pytest

from .test_call_native_controls import call_card
from .test_apply import people, signed, wire, acknowledge
from services import chat_action_dispatch as dispatch, chat_call_pages

NOW = 2_000_000
PRIVATE_TTL = 7 * 86400


def _review(db, owner, ident, expires, quote):
    db.execute(
        """INSERT INTO chat_call_page_reviews(id,scope,link_id,job_id,version,digest,refreshes,boot_id,
        review_hash,quotes,total,expires) VALUES(?,?,?,?,1,?,0,?,?,?,1,?)""",
        (
            ident,
            "scope-" + ident,
            owner.link_id,
            "a" * 32,
            "b" * 64,
            "0" * 32,
            "c" * 64,
            json.dumps({"inputs.message": quote}),
            expires,
        ),
    )
    db.execute(
        "INSERT INTO chat_call_review_pages VALUES(?,1,NULL,'native-page',1)", (ident,)
    )


def test_periodic_purge_deletes_expired_parent_pages_and_orphans_without_new_request(
    call_card,
):
    from services import chat_call_maintenance as maintenance

    store, owner, *_ = call_card
    with store.transaction() as db:
        chat_call_pages.create_tables(db)
        _review(db, owner, "1" * 32, NOW, "EXPIRED_PAGE_QUOTE")
        _review(db, owner, "2" * 32, NOW + 1, "LIVE_PAGE_QUOTE")
        db.execute(
            "INSERT INTO chat_call_review_pages VALUES(?,1,NULL,'orphan-native',1)",
            ("f" * 32,),
        )
    maintenance.purge(now=NOW)
    with store.transaction() as db:
        assert (
            db.execute("SELECT id FROM chat_call_page_reviews").fetchall()[0][0]
            == "2" * 32
        )
        assert [
            row[0] for row in db.execute("SELECT review_id FROM chat_call_review_pages")
        ] == ["2" * 32]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert "EXPIRED_PAGE_QUOTE" not in str(
            [tuple(row) for row in db.execute("SELECT * FROM chat_call_page_reviews")]
        )


def test_seven_day_quotes_are_scrubbed_even_when_home_delivery_is_stuck(call_card):
    from services import chat_call_maintenance as maintenance

    store, owner, _, job, _, _, proof = call_card
    with store.transaction() as db:
        row = db.execute(
            "SELECT * FROM chat_action_intents WHERE id=?", (proof["id"],)
        ).fetchone()
        inputs = json.loads(row["payload"])
        payload = json.dumps(
            {"_review_inputs": inputs, "operator_quotes": {"name": "RAW_CALL_QUOTE"}},
            sort_keys=True,
            separators=(",", ":"),
        )
        db.execute(
            """UPDATE chat_action_intents SET payload=?,digest=?,state='unknown',home_pending=1,
            notice='due',result='RAW_CALL_RESULT',created=?,updated=? WHERE id=?""",
            (
                payload,
                dispatch._digest(row["name"], row["version"], payload),
                NOW - PRIVATE_TTL,
                NOW,
                proof["id"],
            ),
        )
    maintenance.purge(now=NOW)
    with store.transaction() as db:
        row = db.execute(
            "SELECT * FROM chat_action_intents WHERE id=?", (proof["id"],)
        ).fetchone()
        assert (
            row
            and row["state"] == "unknown"
            and row["home_pending"] == 1
            and row["notice"] == "due"
        )
        assert json.loads(row["payload"]) == inputs
        assert row["digest"] == dispatch._digest(
            row["name"], row["version"], row["payload"]
        )
        assert "RAW_CALL" not in str(tuple(row))
        assert (
            db.execute(
                "SELECT used FROM chat_decision_cards WHERE item=?", (proof["id"],)
            ).fetchone()[0]
            == 1
        )


def test_purge_is_bounded_and_live_quotes_survive(call_card):
    from services import chat_call_maintenance as maintenance

    store, owner, *_ = call_card
    with store.transaction() as db:
        chat_call_pages.create_tables(db)
        for index in range(maintenance.REVIEW_BATCH + 2):
            _review(db, owner, f"{index:032x}", NOW, "EXPIRED")
        _review(db, owner, "f" * 32, NOW + 1, "LIVE")
    maintenance.purge(now=NOW)
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_call_page_reviews WHERE expires<=?", (NOW,)
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT quotes FROM chat_call_page_reviews WHERE id=?", ("f" * 32,)
            )
            .fetchone()[0]
            .find("LIVE")
            >= 0
        )
    maintenance.purge(now=NOW)
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_call_page_reviews WHERE expires<=?", (NOW,)
            ).fetchone()[0]
            == 0
        )


def test_disabled_call_and_edit_wording_never_enter_opt_in_activity(call_card, signed):
    store, owner, _, job, events, _, proof = call_card
    original_content = json.dumps(job["content"], sort_keys=True)
    with store.transaction() as db:
        db.execute("INSERT OR REPLACE INTO assistant_activity_settings VALUES(1,1)")
        db.execute("UPDATE chat_action_switches SET enabled=0 WHERE name='call.place'")
    refused = signed(
        "/internal/chat/message",
        {
            **wire(owner),
            "text": "call 2765 and say Disabled private wording",
            "want_receipt": True,
        },
    ).json()
    # Calling now uses the conversational harness. With Ask AVA off, this
    # request returns its ordinary text fallback rather than the removed
    # deterministic call parser's wording.
    assert refused["kind"] == "text" and "card" not in refused
    assert "Disabled private wording" not in str(refused)
    assert not events and job["state"] == "draft"
    assert json.dumps(job["content"], sort_keys=True) == original_content
    with store.transaction() as db:
        db.execute("UPDATE chat_action_switches SET enabled=1 WHERE name='call.place'")
    edit = signed(
        "/internal/chat/proposal-decision",
        {**wire(owner), "action": "call_edit", "native": "call-native", "proof": proof},
    ).json()
    acknowledge(signed, wire(owner), edit)
    signed(
        "/internal/chat/message",
        {
            **wire(owner),
            "text": "The replacement private wording",
            "want_receipt": True,
        },
    )
    with store.transaction() as db:
        rows = db.execute(
            "SELECT message_text FROM assistant_actions WHERE kind='message'"
        ).fetchall()
        assert rows and all(row[0] is None for row in rows)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert not events and job["state"] == "draft"
    assert json.dumps(job["content"], sort_keys=True) == original_content


def test_expired_review_purge_removes_its_delivery_receipt(call_card):
    from services import (
        chat_call_maintenance as maintenance,
        bot_control,
        chat_approval,
    )

    store, owner, *_ = call_card
    token = bot_control.issue_receipt(owner, owner.external_id)
    digest = chat_approval._receipt(token)
    with store.transaction() as db:
        chat_call_pages.create_tables(db)
        _review(db, owner, "9" * 32, NOW, "PRIVATE_PAGE_QUOTE")
        db.execute(
            "UPDATE chat_call_review_pages SET receipt=? WHERE review_id=?",
            (digest, "9" * 32),
        )
        assert db.execute(
            "SELECT 1 FROM bot_exchange_receipts WHERE receipt=?", (digest,)
        ).fetchone()
    maintenance.purge(now=NOW)
    with store.transaction() as db:
        assert not db.execute(
            "SELECT 1 FROM bot_exchange_receipts WHERE receipt=?", (digest,)
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM chat_call_review_pages WHERE review_id=?", ("9" * 32,)
        ).fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.asyncio
async def test_periodic_accounts_loop_purges_even_when_recovery_fails(
    call_card, monkeypatch
):
    import asyncio
    from threading import Event
    from services import (
        chat_actions,
        chat_call_maintenance as maintenance,
        oneshot_controls,
    )

    store, owner, *_ = call_card
    with store.transaction() as db:
        chat_call_pages.create_tables(db)
        _review(db, owner, "8" * 32, NOW, "PERIODIC_PRIVATE_QUOTE")
    original = maintenance.purge
    monkeypatch.setattr(maintenance, "purge", lambda: original(now=NOW))

    def unavailable():
        raise OSError("fixture recovery unavailable")

    monkeypatch.setattr(dispatch, "recover", unavailable)
    flushed = Event()
    monkeypatch.setattr(oneshot_controls, "flush_audit", flushed.set)
    async with chat_actions.maintenance():
        assert await asyncio.to_thread(flushed.wait, 1)
    with store.transaction() as db:
        assert not db.execute(
            "SELECT 1 FROM chat_call_page_reviews WHERE id=?", ("8" * 32,)
        ).fetchone()


def test_idle_expired_name_request_loses_its_in_memory_wording(call_card):
    from services import (
        chat_call_maintenance as maintenance,
        chat_call_request as request,
    )

    key = ("fixture-expired-call",)
    with request._LOCK:
        request._PENDING[key] = (
            request.time.monotonic() - 1,
            "PRIVATE_PENDING_WORDING",
            "PRIVATE_TYPED_QUOTE",
            frozenset(),
        )
    maintenance.purge(now=NOW)
    with request._LOCK:
        assert key not in request._PENDING

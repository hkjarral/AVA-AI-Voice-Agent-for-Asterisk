"""Long native review cannot mint approval until every exact page is delivered."""

import json
import time

import pytest

from .test_apply import people, signed, wire
from .installations import source


@pytest.fixture
def review(people, tmp_path, monkeypatch):
    from agents_store import AgentsStore
    from services import (
        chat_authority,
        chat_action_settings,
        chat_call_flow,
        oneshot_controls,
    )
    from src.core import oneshot_jobs as jobs
    from src.core.call_history import CallHistoryStore
    from src.core.oneshot_content import TOOLS, CallContent
    from services.chat_call_action import _bound

    store, (old, other, _) = people
    store.update(old.on_behalf_of.id, extra_capabilities=("outbound.call",))
    person = chat_authority.resolve("telegram", old.external_id, **source())
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "history.db"))
    with AgentsStore() as db:
        db.create(
            display_name="Inbound",
            slug="inbound",
            provider="local",
            prompt="Help",
            greeting="Hi",
        )
        db.create(
            display_name="Outbound",
            slug="outbound",
            provider="local",
            prompt="Full instructions. " * 450,
            greeting="Hello",
            tools_json=json.dumps(sorted(TOOLS)),
            tool_configs_json=json.dumps(
                {
                    "transfer": {
                        "destination_policy": "selected",
                        "destination_keys": ["desk"],
                    },
                    "microsoft_calendar": {
                        "account_policy": "selected",
                        "account_keys": ["main"],
                    },
                }
            ),
            email_enabled=False,
        )
    CallHistoryStore()
    oneshot_controls.view()
    chat_action_settings.configure_action(
        "call.place", True, expected=1, actor=person.on_behalf_of
    )
    with store.transaction() as db:
        chat_call_flow.observe_boot_in(
            db,
            person.channel,
            person.generation,
            person.installation_binding,
            "d" * 32,
            int(time.time()),
            True,
        )
    job = jobs.create_draft(
        person.on_behalf_of.id,
        __import__("services.chat_approval", fromlist=["_scope"])._scope(
            person, person.external_id
        ),
        "outbound",
        CallContent(
            number="15555550123",
            recipient="Example",
            message="Update",
            greeting="Hello",
            prompt="Full instructions. " * 450,
        ),
    )
    # This suite exercises the legacy delivery-fenced paginator itself. The
    # natural call card is now compact and exposes full instructions in Details.
    from dataclasses import replace
    from services import chat_actions
    entry=chat_actions.ACTIONS["call.place"]
    compact_preview=entry.preview
    monkeypatch.setitem(chat_actions.ACTIONS,"call.place",replace(entry,
        preview=lambda bound:[*compact_preview(bound),["Instructions",jobs.get(bound.job_id)["content"]["prompt"]]]))
    return store, person, other, job, _bound(job)


def test_long_review_uses_readonly_pages_and_no_early_confirmation(review):
    from services import chat_actions

    store, person, _, job, bound = review
    card, proof = chat_actions.card_for_bound(
        person, person.external_id, chat_actions.ACTIONS["call.place"], bound
    )
    assert proof is None and card["card"]["kind"] == "call_review_page"
    text = str(card["card"]["fields"])
    assert "Page 1 of " in text and f'/ava-bot?draft={job["job_id"]}#calling' in text
    assert {button["action"] for button in card["card"]["buttons"]} == {
        "call_page_next",
        "call_page_retry",
    }
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_action_intents WHERE name='call.place'"
            ).fetchone()[0]
            == 0
        )


def test_missing_page_blocks_approval_and_retry_is_bound_to_same_sender(review):
    from services import chat_actions, chat_call_pages as pages

    _, person, other, _, bound = review
    card, _ = chat_actions.card_for_bound(
        person, person.external_id, chat_actions.ACTIONS["call.place"], bound
    )
    button = card["card"]["buttons"][0]
    proof = {
        "action": "confirm",
        "id": button["item_id"],
        "version": button["version"],
        "hash": button["hash"],
    }
    assert (
        pages.control(other, other.external_id, "call_page_next", "missing", proof)
        is None
    )
    result = pages.control(
        person, person.external_id, "call_page_next", "missing", proof
    )
    assert result and "not delivered" in str(result).lower() and result[1] is None


def test_over_native_page_limit_links_same_draft_without_confirmation(review):
    from services import chat_call_pages as pages, chat_actions

    _, person, _, job, bound = review
    card, proof = pages.start(
        person,
        person.external_id,
        chat_actions.ACTIONS["call.place"],
        bound,
        [["Full instructions", "x" * 40000]],
        {},
    )
    assert (
        proof is None
        and card["kind"] == "text"
        and f'/ava-bot?draft={job["job_id"]}#calling' in card["text"]
    )


def test_signed_ack_chain_budget_pause_retry_then_final_confirmation(
    review, signed, monkeypatch
):
    from services import bot_control, chat_action_dispatch as dispatch, chat_call_flow
    from src.core import oneshot_jobs as jobs

    store, person, other, job, _ = review
    now = [int(time.time())]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    monkeypatch.setattr(bot_control, "_now", lambda: now[0])
    monkeypatch.setattr(jobs, "_clock", lambda: now[0])
    identity = wire(person)
    response = signed(
        "/internal/chat/message",
        {**identity, "text": "call review " + job["job_id"], "want_receipt": True},
    ).json()
    assert response.get("card", {}).get("kind") == "call_review_page", response
    count = 0
    stopped = None
    while response.get("card", {}).get("kind") == "call_review_page":
        allowed = signed(
            "/internal/chat/message",
            {**identity, "kind": "check_delivery", "receipt": response["receipt"]},
        ).json()
        if not allowed["accepted"]:
            stopped = response
            break
        count += 1
        ack = signed(
            "/internal/chat/message",
            {
                **identity,
                "kind": "delivered",
                "receipt": response["receipt"],
                "native_ref": f"page-{count}",
            },
        ).json()
        assert ack["accepted"] and ack.get("next"), ack
        response = ack["next"]
        with store.transaction() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM chat_action_intents WHERE name='call.place'"
                ).fetchone()[0]
                == 0
            )
    assert stopped and count == 4
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_feed_attempts").fetchone()[0] == 4
    assert (
        not signed(
            "/internal/chat/proposal-decision",
            {**identity, "native": "page-4", "action": "confirm"},
        )
        .json()
        .get("card", {})
        .get("buttons")
    )
    now[0] += 301
    with store.transaction() as db:
        chat_call_flow.observe_boot_in(
            db,
            person.channel,
            person.generation,
            person.installation_binding,
            "d" * 32,
            now[0],
            True,
        )
    response = signed(
        "/internal/chat/message",
        {**identity, "text": "Send pages again", "want_receipt": True},
    ).json()
    assert response["card"]["kind"] == "call_review_page", response
    assert not signed(
        "/internal/chat/message",
        {**identity, "kind": "check_delivery", "receipt": stopped["receipt"]},
    ).json()["accepted"]
    while response.get("card", {}).get("kind") == "call_review_page":
        assert signed(
            "/internal/chat/message",
            {**identity, "kind": "check_delivery", "receipt": response["receipt"]},
        ).json()["accepted"]
        count += 1
        ack = signed(
            "/internal/chat/message",
            {
                **identity,
                "kind": "delivered",
                "receipt": response["receipt"],
                "native_ref": f"page-{count}",
            },
        ).json()
        assert ack["accepted"] and ack.get("next"), ack
        response = ack["next"]
    assert response["card"]["kind"] == "action_review" and f"pages 1 to {count}" in str(
        response
    )
    original_final = response
    original_id = response["card"]["buttons"][0]["item_id"]
    # Simulate exit after the generic confirmation marker committed but before
    # the page-session pointer was stored. Retry recovers the same intent.
    with store.transaction() as db:
        db.execute("UPDATE chat_call_page_reviews SET final_intent=NULL")
    response = signed(
        "/internal/chat/proposal-decision",
        {**identity, "action": "call_page_retry", "native": f"page-{count}"},
    ).json()
    assert response["card"]["buttons"][0]["item_id"] == original_id
    assert not signed(
        "/internal/chat/message",
        {**identity, "kind": "check_delivery", "receipt": original_final["receipt"]},
    ).json()["accepted"]
    assert signed(
        "/internal/chat/message",
        {**identity, "kind": "check_delivery", "receipt": response["receipt"]},
    ).json()["accepted"]
    assert signed(
        "/internal/chat/message",
        {
            **identity,
            "kind": "delivered",
            "receipt": response["receipt"],
            "native_ref": "final-review",
        },
    ).json()["accepted"]
    with store.transaction() as db:
        row = db.execute(
            "SELECT deadline,created FROM chat_action_intents WHERE name='call.place'"
        ).fetchone()
        assert (
            row["deadline"] == min(now[0] + 600, job["expires"])
            and row["created"] == now[0]
        )
        assert (
            db.execute("SELECT count(*) FROM chat_feed_attempts").fetchone()[0]
            == count - 4 + 1
        )
    assert (
        not signed(
            "/internal/chat/proposal-decision",
            {**wire(other), "native": "final-review", "action": "confirm"},
        )
        .json()
        .get("card", {})
        .get("buttons")
    )


@pytest.mark.parametrize(
    "change", ["edit", "boot", "grant", "unlink", "expiry", "room"]
)
def test_page_receipt_is_rechecked_after_every_security_or_content_transition(
    review, change, monkeypatch
):
    from services import (
        chat_actions,
        chat_call_pages as pages,
        bot_control,
        chat_call_flow,
        chat_links,
        chat_action_dispatch as dispatch,
    )
    from src.core import oneshot_jobs as jobs

    store, person, _, job, bound = review
    offered = chat_actions.card_for_bound(
        person, person.external_id, chat_actions.ACTIONS["call.place"], bound
    )
    response = pages.receipt_response(person, person.external_id, offered)
    assert response and bot_control.accept_receipt(
        person, person.external_id, response["receipt"], check_delivery=True
    )
    if change == "edit":
        jobs.edit(
            job["job_id"],
            person.on_behalf_of.id,
            bound.binding,
            bound.version,
            bound.content_hash,
            {"extra_instruction": "Changed instructions"},
        )
    if change == "boot":
        with store.transaction() as db:
            chat_call_flow.observe_boot_in(
                db,
                person.channel,
                person.generation,
                person.installation_binding,
                "e" * 32,
                int(time.time()),
                True,
            )
    if change == "grant":
        store.update(person.on_behalf_of.id, extra_capabilities=())
    if change == "unlink":
        chat_links.remove_link(person.link_id, owner=person.on_behalf_of.id)
    if change == "expiry":
        monkeypatch.setattr(dispatch, "_now", lambda: job["expires"] + 1)
    room = (
        person.external_id + "\nother-thread"
        if change == "room"
        else person.external_id
    )
    assert not bot_control.accept_receipt(
        person, room, response["receipt"], check_delivery=False, native_ref="old-page"
    )
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM chat_action_intents WHERE name='call.place'"
            ).fetchone()[0]
            == 0
        )

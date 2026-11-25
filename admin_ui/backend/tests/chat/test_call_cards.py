"""Operator cards use saved call observations and the current chat audience."""

from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from unittest.mock import AsyncMock

import pytest

from services import call_cards as cards
from services.chat_authority import ChatPrincipal
from services.principal import Principal
from src.core.call_history import CallHistoryStore, CallRecord

CAPS = frozenset({"calls.read", "calls.content"})
START = datetime(2026, 2, 7, 2, 15, tzinfo=timezone.utc)
FIXTURES = Path(__file__).resolve().parents[4] / "tests/fixtures/call_stage_cases"


def actor(audience="direct", caps=CAPS):
    user = Principal("user", "operator", "operator", caps, False)
    return ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        caps,
        False,
        user,
        "slack",
        "sender",
        None if audience == "direct" else "room",
        audience,
    )


def row(**updates):
    return replace(
        CallRecord(
            call_id="native-leg",
            caller_name="Mina Hale",
            caller_number="+15550100200",
            start_time=START,
            end_time=START,
            duration_seconds=64.5,
            context_name="front-desk",
        ),
        **updates,
    ).to_dict()


def stages(**more):
    return {"stage_events": {"v": 1, "events": {}, **more}}


def field_map(record, viewer=None):
    card = cards.build_card(record, viewer or actor(), zone="America/Los_Angeles")
    assert card["kind"] == "call_feed" and card["buttons"] == []
    assert len(json.dumps(card, ensure_ascii=False).encode()) < 1500
    return dict(card["fields"])


@pytest.mark.parametrize(
    "outcome,classification,words",
    [
        ("completed", "handled", "Handled"),
        ("abandoned", "missed", "conversation"),
        ("no_input_timeout", "missed", "response"),
        ("error", "failed", "stage unconfirmed"),
        ("other-untrusted-value", "unknown", "unconfirmed"),
    ],
)
def test_old_record_outcomes_and_distinct_first_lines(outcome, classification, words):
    record = row(outcome=outcome)
    assert cards.classify(record) == classification
    fields = field_map(record)
    assert words.lower() in fields["Outcome"].lower()
    if classification in ("missed", "failed"):
        assert classification.title() in next(iter(fields.values()))
        assert any(not char.isascii() for char in next(iter(fields.values())))
    assert fields["Time"] == "2026-02-06 18:15 PST"
    assert fields["Duration"] == "1m 5s"


@pytest.mark.parametrize(
    "fixture,classification,phrase",
    [
        ("handler-blind-accepted", "handled", "could not confirm"),
        ("handler-blind-rejected", "failed", "transfer"),
    ],
)
def test_persisted_real_handler_transfer_verdicts(fixture, classification, phrase):
    record = row(transfer_destination="204")
    record.update(json.loads((FIXTURES / f"{fixture}.json").read_text())["record"])
    assert cards.classify(record) == classification
    assert phrase in field_map(record)["Outcome"].lower()
    assert "nobody answered" not in field_map(record)["Outcome"].lower()


def test_only_observed_pbx_answer_and_no_ambiguous_target_on_retry():
    def transfer(source, attempt):
        return row(
            outcome="transferred",
            transfer_destination="204",
            diagnostics_snapshot=stages(
                transfer={"state": "answered", "source": source, "attempt": attempt, "at_ms": 83}
            ),
        )

    assert field_map(transfer("asterisk", 1))["Outcome"] == "Transferred to 204 and answered"
    assert "and answered" not in field_map(transfer("engine", 1))["Outcome"]
    assert "204" not in field_map(transfer("asterisk", 2))["Outcome"]
    assert "204" not in field_map(transfer("asterisk", 1), actor(caps={"calls.read"}))["Outcome"]


def test_remote_release_never_identifies_person_or_infers_greeting_active_from_first_audio():
    block = stages(
        events={"greeting_audio_first_sent": {"source": "engine", "at_ms": 8}},
        hangup={"source": "asterisk", "side": "remote", "cause": 16, "at_ms": 50},
    )
    record = row(outcome="abandoned", diagnostics_snapshot=block)
    outcome = field_map(record)["Outcome"]
    assert "caller’s side or the phone system" in outcome and "greeting" not in outcome
    record["diagnostics_snapshot"]["stage_events"]["hangup"].update(source="engine", side="ava")
    assert field_map(record)["Outcome"] == "AVA ended the call"


def test_stage_specific_failure_and_void_voicemail_claims():
    record = row(
        outcome="error",
        diagnostics_snapshot=stages(
            errors={
                "provider_setup": {
                    "source": "provider",
                    "at_ms": 12,
                    "error_class": "authentication",
                }
            }
        ),
    )
    assert "connecting to the provider" in field_map(record)["Outcome"]
    from src.tools.execution_history import build_in_call_tool_record

    tool = build_in_call_tool_record(
        call_id="leg",
        tool_call_id="invoke",
        tool_name="leave_voicemail",
        parameters={},
        result={"status": "success", "action": "voicemail_completed"},
    )
    assert (
        field_map(row(outcome="transferred", tool_calls=[tool]))["Outcome"] == "Sent to voicemail"
    )
    assert field_map(row(tool_calls=[dict(tool, status="pending")]))["Outcome"] == "Handled"


def test_current_audience_rechecked_at_card_and_model_boundaries():
    call = row(conversation_history=[{"role": "user", "content": "Can I change my appointment?"}])
    direct = field_map(call)
    assert direct["Caller"] == "Mina Hale · +15550100200"
    assert direct["Summary"] == "Summary unavailable: no assistant model is set up."
    limited = actor(caps={"calls.read"})
    restricted = field_map(call, limited)
    assert "Caller" not in restricted and "Summary" not in restricted
    assert field_map(call, actor("counts")) == {"Calls": "1 call"}
    assert cards.build_card(call, actor(caps=set())) is None
    assert cards.build_card(call, actor("unknown")) is None


@pytest.fixture
def history(monkeypatch, tmp_path):
    path = tmp_path / "calls.sqlite"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    CallHistoryStore(str(path))
    with sqlite3.connect(path) as db:
        for ident, method, end in (
            ("ordinary", "ai_agent", START.isoformat()),
            ("phone", "system_phone", START.isoformat()),
        ):
            db.execute(
                """INSERT INTO call_records (id,call_id,routing_method,end_time,start_time,outcome,context_name,
                    caller_name,caller_number,call_metadata,conversation_history) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ident,
                    "same-native-id",
                    method,
                    end,
                    START.isoformat(),
                    "completed",
                    "desk",
                    "Mina Hale",
                    "+15550100200",
                    '{"api_key":"never-export-this-value"}',
                    json.dumps(
                        [
                            {
                                "role": "user",
                                "content": "Can I change my appointment? never-export-this-value",
                            }
                        ]
                    ),
                ),
            )
    return path


def test_exact_read_excludes_system_active_and_ungranted_data_and_rechecks_deletion(history):
    restricted = cards.read_call("ordinary", actor(caps={"calls.read"}))
    assert cards.classify(restricted) == "handled"
    assert not any(
        s in repr(restricted) for s in ("Mina Hale", "+1555", "appointment", "never-export")
    )
    assert "never-export" not in repr(cards.read_call("ordinary", actor()))
    for ident in ("phone", "ongoing", "same-native-id", "missing"):
        assert cards.read_call(ident, actor()) is None
    with sqlite3.connect(history) as db:
        db.execute("DELETE FROM call_records WHERE id='ordinary'")
    assert cards.read_call("ordinary", actor()) is None


def test_oversize_or_unparseable_private_sources_omit_all_private_fields(history):
    with sqlite3.connect(history) as db:
        db.execute(
            "UPDATE call_records SET call_metadata=zeroblob(200000), diagnostics_snapshot='{'"
        )
    record = cards.read_call("ordinary", actor())
    assert "Mina" not in repr(record)
    assert "Caller" not in field_map(record)


def test_legacy_database_remains_read_only(monkeypatch, tmp_path):
    path = tmp_path / "legacy"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE call_records(id TEXT PRIMARY KEY, start_time TEXT, end_time TEXT, outcome TEXT)"
        )
        db.execute(
            "INSERT INTO call_records VALUES('id',?,?, 'transferred')",
            (START.isoformat(), START.isoformat()),
        )
        db.execute(
            "INSERT INTO call_records VALUES('ongoing',?,NULL, 'completed')", (START.isoformat(),)
        )
    before = path.read_bytes()
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    record = cards.read_call("id", actor())
    assert "could not confirm" in field_map(record)["Outcome"]
    assert cards.read_call("ongoing", actor()) is None
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_model_selects_only_redacted_observed_topics_no_free_outcome_or_private_payload(
    history, monkeypatch
):
    from assistant import runtime

    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": True, "provider": "local"})

    class Limits:
        def acquire(self, owner):
            return "slot"

    monkeypatch.setattr(runtime, "AskLimits", Limits)
    release = AsyncMock()
    monkeypatch.setattr(runtime, "_release", release)
    reply = {
        "provider": "local",
        "model": "configured",
        "mode": "adapter",
        "message": {"role": "assistant", "content": "1"},
    }
    complete = AsyncMock(return_value=reply)
    monkeypatch.setattr(runtime, "_complete", complete)
    record = cards.read_call("ordinary", actor())
    summary = await cards.summarize_call(record, actor())
    card = cards.build_card(record, actor(), summary=summary)
    assert "appointment" in dict(card["fields"])["Summary"].lower()
    body = complete.await_args.args[0]
    assert body["tools"] == [] and "never-export" not in repr(body) and "Mina" not in repr(body)
    reply["message"]["content"] = "The caller hung up."
    summary = await cards.summarize_call(record, actor())
    assert (
        dict(cards.build_card(record, actor(), summary=summary)["fields"])["Summary"]
        == "Summary unavailable."
    )
    for principal in (actor("counts"), actor(caps={"calls.read"})):
        assert await cards.summarize_call(record, principal) is None
    assert complete.await_count == 2 and release.await_count == 2


def test_classification_read_never_loads_transcript_or_identity(history, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("a feed filter loaded caller content")

    monkeypatch.setattr(cards, "_bounded_private", unexpected)
    assert cards.read_classification("ordinary", actor()) == "handled"
    with sqlite3.connect(history) as db:
        db.execute("UPDATE call_records SET outcome='no_input_timeout' WHERE id='ordinary'")
    assert cards.read_classification("ordinary", actor()) == "missed"
    assert cards.read_classification("phone", actor()) is None
    assert cards.read_classification("ordinary", actor(caps=set())) is None


def test_reserved_transfer_ownership_is_not_a_confirmed_handoff():
    record = row(
        outcome="transferred",
        transfer_destination="204",
        diagnostics_snapshot=stages(
            transfer={"state": "requested", "attempt": 1, "source": "engine", "at_ms": 2}
        ),
    )
    assert field_map(record)["Outcome"] == "Transfer requested; handoff unconfirmed"
    assert cards.classify(record) == "unknown"

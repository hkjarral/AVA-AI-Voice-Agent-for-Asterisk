"""Caller-confirmed callback notes; no outbound or post-call language inference."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
import json, sqlite3
import pytest
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.core.call_history import CallHistoryStore, CallRecord
from src.tools.context import ToolExecutionContext
from src.tools.business.record_callback_request import RecordCallbackRequestTool
from src.tools.execution_history import build_in_call_tool_record

PRIVATE = {
    "reason": "Private caller reason",
    "caller_name": "Private Caller",
    "callback_number": "+15551234567",
    "due_at": "2026-12-01T10:00:00-08:00",
}


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "history.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async",
        AsyncMock(return_value=store),
    )
    return store


async def active():
    sessions = SessionStore()
    session = CallSession("call", "channel")
    session.context_name = "desk"
    session.routing_method = "ai_agent"
    await sessions.upsert_call(session)
    return (
        sessions,
        session,
        ToolExecutionContext(
            call_id="call",
            caller_channel_id="channel",
            session_store=sessions,
            tool_call_id="invoke-1",
        ),
    )


@pytest.mark.asyncio
async def test_queue_is_not_saved_ack_and_actual_engine_final_save_creates_one_note(
    history,
):
    sessions, session, context = await active()
    tool = RecordCallbackRequestTool()
    result = await tool.execute(PRIVATE, context)
    assert result["status"] == "pending" and result["durable"] is False
    assert "not saved" in result["message"].lower()
    with sqlite3.connect(history._db_path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0
    from src.engine import Engine

    engine = Engine.__new__(Engine)
    engine.session_store = sessions
    session.cleanup_in_progress = True
    await engine._persist_call_history(session, "call")
    await engine._persist_call_history(session, "call")
    with sqlite3.connect(history._db_path) as db:
        row = db.execute(
            "SELECT kind,origin,text,callback_number,due_at,author_id,created_at FROM call_notes"
        ).fetchone()
        assert (
            row[:2] == ("call_back", "agent")
            and "Private caller reason" in row[2]
            and "Private Caller" in row[2]
        )
        assert (
            row[3] == PRIVATE["callback_number"]
            and row[4] == "2026-12-01T18:00:00+00:00"
        )
        assert row[5].startswith("agent") and datetime.fromisoformat(row[6])
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM call_records").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_retries_corrections_cleanup_and_wrong_channel_never_resurrect(history):
    sessions, session, context = await active()
    tool = RecordCallbackRequestTool()
    assert (await tool.execute(PRIVATE, context))["status"] == "pending"
    assert (await tool.execute(PRIVATE, context))["status"] == "pending"
    changed = {**PRIVATE, "reason": "Corrected request"}
    assert (await tool.execute(changed, context))["status"] == "error"
    context.tool_call_id = "invoke-2"
    assert (await tool.execute(changed, context))["status"] == "pending"
    assert session.callback_request["reason"] == "Corrected request"
    context.tool_call_id = "invoke-1"
    assert (await tool.execute(PRIVATE, context))["status"] == "pending"
    assert session.callback_request["reason"] == "Corrected request"
    context.caller_channel_id = "another-channel"
    assert (await tool.execute(PRIVATE, context))["status"] == "error"
    context.caller_channel_id = "channel"
    session.cleanup_in_progress = True
    assert (await tool.execute(PRIVATE, context))["status"] == "error"
    await sessions.remove_call("call")
    assert session.callback_request is None
    assert (await tool.execute(PRIVATE, context))["status"] == "error"
    assert await sessions.get_by_call_id("call") is None


@pytest.mark.asyncio
async def test_disabled_history_and_restart_do_not_claim_or_create_saved_request(
    history,
):
    sessions, session, context = await active()
    tool = RecordCallbackRequestTool()
    history._enabled = False
    assert (await tool.execute(PRIVATE, context))[
        "status"
    ] == "error" and session.callback_request is None
    history._enabled = True
    assert (await tool.execute(PRIVATE, context))["status"] == "pending"
    restarted = SessionStore()
    assert await restarted.get_by_call_id("call") is None
    with sqlite3.connect(history._db_path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"call_id": "other"},
        {"reason": ""},
        {"reason": "x" * 2001},
        {"callback_number": "15551234567"},
        {"due_at": "tomorrow"},
        {"caller_name": "x\x00y"},
    ],
)
async def test_invalid_private_input_returns_fixed_error_without_reflection(
    history, change
):
    _, session, context = await active()
    result = await RecordCallbackRequestTool().execute({**PRIVATE, **change}, context)
    assert result["status"] == "error" and session.callback_request is None
    assert all(value not in json.dumps(result) for value in PRIVATE.values())


@pytest.mark.parametrize("mode", ["strict", "show_routing", "off"])
def test_private_callback_input_never_enters_tool_history_even_with_redaction_off(mode):
    record = build_in_call_tool_record(
        call_id="call",
        tool_call_id="invocation",
        tool_name="record_callback_request",
        parameters=PRIVATE,
        result={"status": "pending", "durable": False, "message": "Not saved yet."},
        redaction_mode=mode,
    )
    assert record["status"] == "success" and record["result"] == "pending"
    assert record["params"] == {} and all(
        value not in json.dumps(record) for value in PRIVATE.values()
    )


@pytest.mark.asyncio
async def test_replay_cannot_recreate_deleted_note_or_overwrite_operator_edit(history):
    _, session, context = await active()
    await RecordCallbackRequestTool().execute(PRIVATE, context)
    record = CallRecord(
        id=session.history_record_id,
        call_id="call",
        start_time=datetime.now(timezone.utc),
        end_time=datetime.now(timezone.utc),
    )
    assert await history.save(record, callback_request=session.callback_request)
    with sqlite3.connect(history._db_path) as db:
        db.execute(
            "UPDATE call_notes SET text='Operator correction',done=1,version=version+1"
        )
    assert await history.save(record, callback_request=session.callback_request)
    with sqlite3.connect(history._db_path) as db:
        assert db.execute("SELECT text,done FROM call_notes").fetchone() == (
            "Operator correction",
            1,
        )
        db.execute("DELETE FROM call_notes")
    assert await history.save(record, callback_request=session.callback_request)
    with sqlite3.connect(history._db_path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0
    assert await history.delete(record.id)
    assert not await history.save(record, callback_request=session.callback_request)
    with sqlite3.connect(history._db_path) as db:
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_wrong_parent_and_erased_call_reject_before_private_queue(history):
    _, session, context = await active()
    now = datetime.now(timezone.utc)
    record = CallRecord(
        id=session.history_record_id, call_id="call", start_time=now, end_time=now
    )
    assert await history.save(record)
    assert await history.delete(record.id)
    assert (await RecordCallbackRequestTool().execute(PRIVATE, context))[
        "status"
    ] == "error"
    assert session.callback_request is None
    other = CallRecord(call_id="call", start_time=now, end_time=now)
    assert await history.save(other)
    assert (await RecordCallbackRequestTool().execute(PRIVATE, context))[
        "status"
    ] == "error"


@pytest.mark.asyncio
async def test_request_does_not_change_identity_routing_or_diagnostics(history, capsys):
    _, session, context = await active()
    session.call_metadata = {"tier": "gold"}
    session.transfer_destination = "200"
    result = await RecordCallbackRequestTool().execute(PRIVATE, context)
    assert (
        result["status"] == "pending"
        and session.caller_name is None
        and session.caller_number is None
    )
    assert (
        session.call_metadata == {"tier": "gold"}
        and session.transfer_destination == "200"
        and session.routing_method == "ai_agent"
    )
    output = capsys.readouterr()
    assert all(value not in output.out + output.err for value in PRIVATE.values())


def test_default_registry_and_provider_schemas_include_only_selected_callback_tool():
    from src.tools.registry import ToolRegistry

    registry = ToolRegistry.isolated()
    registry.initialize_default_tools()
    assert registry.get("record_callback_request") is not None
    for method in (
        "to_deepgram_schema_filtered",
        "to_openai_schema_filtered",
        "to_openai_realtime_schema_filtered",
        "to_elevenlabs_schema_filtered",
        "to_local_llm_schema_filtered",
    ):
        schemas = getattr(registry, method)(["record_callback_request"])
        assert len(schemas) == 1 and "record_callback_request" in json.dumps(schemas)
    assert registry.to_openai_schema_filtered(
        ["hangup_call"]
    ) and not registry.is_tool_allowed("record_callback_request", ["hangup_call"])


@pytest.mark.asyncio
async def test_independent_final_writers_commit_only_one_shared_note(history):
    import asyncio

    _, session, context = await active()
    assert (await RecordCallbackRequestTool().execute(PRIVATE, context))[
        "status"
    ] == "pending"
    now = datetime.now(timezone.utc)
    record = CallRecord(
        id=session.history_record_id, call_id="call", start_time=now, end_time=now
    )
    other = CallHistoryStore(history._db_path)
    assert all(
        await asyncio.gather(
            history.save(record, callback_request=session.callback_request),
            other.save(record, callback_request=session.callback_request),
        )
    )
    with sqlite3.connect(history._db_path) as db:
        assert db.execute("SELECT count(*) FROM call_records").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM call_notes").fetchone()[0] == 1
        assert (
            db.execute("SELECT count(*) FROM agent_callback_requests").fetchone()[0]
            == 1
        )

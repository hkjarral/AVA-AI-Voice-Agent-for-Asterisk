"""Actual shared note/grant/alert integration with a synthetic active call."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
import pytest
from services.accounts import AccountStore
from services.principal import Principal
from services import (
    call_notes,
    chat_alert_evaluator as evaluator,
    chat_alert_sources as sources,
    alerts,
)
from src.core.call_history import CallHistoryStore, CallRecord
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.tools.context import ToolExecutionContext
from src.tools.business.record_callback_request import RecordCallbackRequestTool


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth

    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    accounts = AccountStore()
    a = accounts.create("operator", "fixture-password", "admin")
    r = accounts.create("reader", "fixture-password", "viewer")
    actor = Principal("user", a.id, a.username, a.capabilities, True)
    reader = Principal("user", r.id, r.username, r.capabilities, False)
    history = CallHistoryStore(str(tmp_path / "history.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async",
        AsyncMock(return_value=history),
    )
    from services.pbx_state import PBXState

    monkeypatch.setattr(
        sources.PBXStateClient,
        "read",
        AsyncMock(
            return_value=PBXState(
                coverage={
                    "state": "unknown",
                    "since": float(datetime.now(timezone.utc).timestamp()),
                }
            )
        ),
    )
    return history, actor, reader


@pytest.mark.asyncio
async def test_tool_shared_note_completion_and_alert_through_existing_grants(site):
    history, actor, reader = site
    sessions = SessionStore()
    session = CallSession("call", "channel")
    session.routing_method = "ai_agent"
    await sessions.upsert_call(session)
    context = ToolExecutionContext(
        call_id="call",
        caller_channel_id="channel",
        session_store=sessions,
        tool_call_id="one",
    )
    result = await RecordCallbackRequestTool().execute(
        {
            "reason": "Private need",
            "caller_name": "Private Caller",
            "callback_number": "+15551234567",
        },
        context,
    )
    assert result["status"] == "pending" and result["durable"] is False
    now = datetime.now(timezone.utc)
    record = CallRecord(
        id=session.history_record_id,
        call_id="call",
        start_time=now,
        end_time=now,
        routing_method="ai_agent",
    )
    assert await history.save(record, callback_request=session.callback_request)
    note = call_notes.list_notes(actor, record.id)["notes"][0]
    assert (note["kind"], note["origin"], note["author"]) == (
        "call_back",
        "agent",
        "AVA agent",
    )
    with pytest.raises(call_notes.Forbidden):
        call_notes.list_notes(reader, record.id)
    await evaluator.evaluate()
    with alerts._db() as db:
        rows = db.execute("SELECT kind,state,detail FROM alerts").fetchall()
        assert len(rows) == 1 and rows[0]["kind"] == "callback_requested"
        assert "Private" not in str(
            [tuple(r) for r in rows]
        ) and "15551234567" not in str([tuple(r) for r in rows])
    edited = call_notes.edit_note(
        actor,
        record.id,
        note["id"],
        note["version"],
        {"text": "Operator reviewed", "done": True},
    )["notes"][0]
    assert edited["done_by"] == "operator" and edited["done_at"]
    assert await history.save(record, callback_request=session.callback_request)
    assert (
        call_notes.list_notes(actor, record.id)["notes"][0]["text"]
        == "Operator reviewed"
    )
    await evaluator.evaluate()
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "resolved"
    reopened = call_notes.edit_note(
        actor, record.id, note["id"], edited["version"], {"done": False}
    )["notes"][0]
    assert reopened["done_at"] is None and reopened["origin"] == "agent"
    await evaluator.evaluate()
    assert len(evaluator.transitions()) == 2  # Reopened work belongs in History, not a duplicate historical notice.


@pytest.mark.asyncio
async def test_operator_entered_callback_stays_note_without_stage5_alert(site):
    history, actor, _ = site
    now = datetime.now(timezone.utc)
    record = CallRecord(
        call_id="human", start_time=now, end_time=now, routing_method="ai_agent"
    )
    assert await history.save(record)
    assert (
        call_notes.add_note(actor, record.id, "Operator follow-up", kind="call_back")[
            "notes"
        ][0]["origin"]
        == "operator"
    )
    await evaluator.evaluate()
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM alerts WHERE kind='callback_requested'"
            ).fetchone()[0]
            == 0
        )


@pytest.mark.asyncio
async def test_normal_catalog_offers_callback_without_engine_probe(site, monkeypatch):
    from api import tools

    monkeypatch.setattr(tools, "_ai_engine_base_urls", lambda: [])
    monkeypatch.setattr(tools.config_api, "_read_merged_config_dict", lambda: {})
    catalog = await tools.get_tool_catalog()
    item = next(r for r in catalog.tools if r.name == "record_callback_request")
    assert (
        item.source == "builtin"
        and item.phase == "in_call"
        and not item.is_global
        and item.requires_channel
    )
    assert {p.name for p in item.parameters} == {
        "reason",
        "caller_name",
        "callback_number",
        "due_at",
    }
    assert item.name in tools.BUILTIN_RESERVED_TOOL_NAMES

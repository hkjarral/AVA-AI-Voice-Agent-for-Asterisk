"""Outbound history references survive the permission-checked model read pipeline."""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from assistant.dispatcher import call_tool
from assistant.model_results import model_result
from assistant.redaction import redact_for
from assistant.testing import FakePrincipal
from assistant.tools import calls
from services.viewer_projection import call_reference
from src.core.call_history import CallHistoryStore, CallRecord


OUTBOUND = "a1" * 16 + ":" + "b2" * 16
INBOUND = "1796010993.168:" + "c3" * 16


def test_outbound_reference_has_a_narrow_grammar_and_keeps_secret_precedence():
    assert call_reference(OUTBOUND) == OUTBOUND
    for invalid in ("a1" * 16, OUTBOUND + "x", "a1" * 15 + ":" + "b2" * 16,
                    "12025550143:" + "b2" * 16, "private caller:" + "b2" * 16):
        assert call_reference(invalid) == "unknown"
    actor = FakePrincipal("calls.read")
    assert redact_for(actor, {"call_id": OUTBOUND})["call_id"] == OUTBOUND
    assert OUTBOUND not in str(redact_for(actor, {"call_id": OUTBOUND}, source={"api_key": OUTBOUND}))


@pytest.mark.usefixtures("isolated_read_audit")
async def test_last_two_calls_keep_references_through_redaction_and_bounded_reads(tmp_path, monkeypatch):
    from api import calls as calls_api

    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    monkeypatch.setattr(calls_api, "_agent_name_map", lambda: {})
    store = CallHistoryStore(str(path))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    now = datetime.now(timezone.utc)
    for index, reference in enumerate((OUTBOUND, INBOUND)):
        assert await store.save(CallRecord(
            call_id=reference, start_time=now-timedelta(minutes=index), end_time=now,
            duration_seconds=30, context_name="desk",
            routing_method="ai_agent", outcome="completed", caller_number="+12025550143",
            caller_name="Fixture Person", conversation_history=[{"role": "user", "content": "Private fixture words"}]))
    actor = FakePrincipal("calls.read")
    result = await call_tool(actor, "query_calls", {"period": "all", "include_calls": True, "limit": 2})
    model_copy = json.loads(model_result("query_calls", result, {}))["untrusted_tool_result"]
    references = [row["call_id"] for row in model_copy["calls"]]
    assert references == [OUTBOUND, INBOUND]
    assert "Fixture Person" not in str(model_copy) and "+12025550143" not in str(model_copy)
    for reference in references:
        details = await call_tool(actor, "get_call", {"call_id": reference})
        stages = await call_tool(actor, "get_call_stages", {"call_id": reference})
        assert details["found"] and stages["found"]
        assert details["call"]["call_id"] == reference
        assert "conversation_history" not in details["call"]
        assert "Private fixture words" not in str(details)

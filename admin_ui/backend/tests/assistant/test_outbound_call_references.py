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
    details_by_reference = {}
    for reference in references:
        details = await call_tool(actor, "get_call", {"call_id": reference})
        stages = await call_tool(actor, "get_call_stages", {"call_id": reference})
        assert details["found"] and stages["found"]
        assert details["call"]["call_id"] == reference
        assert "conversation_history" not in details["call"]
        assert "Private fixture words" not in str(details)
        details_by_reference[reference] = details

    # Run the bot's real signed HTTP harness with deterministic completions and
    # the actual permission-checked results above, never a provider or PBX.
    from ava_bot.harness import signing
    from ava_bot.tests.harness.conftest import Harness, answer, context_block, tool_call
    harness_dir = tmp_path / "bot"
    harness_dir.mkdir()
    monkeypatch.setattr(signing, "PRIVATE_MOUNT", harness_dir)
    monkeypatch.setattr(signing, "_mounts", lambda: [(harness_dir, ["rw"], "ext4")])
    harness = await Harness(harness_dir).start()
    try:
        await harness.agent.bootstrap()
        from assistant.registry import tool_schemas
        harness.fake.context = context_block(tools=tool_schemas(actor, agent_tools=True))
        harness.fake.tool_handler = lambda name, args: {"result": (
            result if name == "query_calls" else details_by_reference[args["call_id"]]), "sensitive": False}

        def read_returned_references(request):
            payload = json.loads(request["messages"][-1]["content"])
            ids = [row["call_id"] for row in payload["calls"]]
            assert ids == references
            return answer("", [tool_call("get_call", {"call_id": ref}) for ref in ids])

        def finish_summary(request):
            payloads = [json.loads(msg["content"]) for msg in request["messages"][-2:]]
            assert all(payload["found"] for payload in payloads)
            return answer("Both recent calls completed.")

        harness.fake.completions = [
            answer("", [tool_call("query_calls", {"period": "all", "include_calls": True, "limit": 2})]),
            read_returned_references, finish_summary]
        await harness.turn("Summarize the last two calls.")
        assert harness.fake.replies()[-1]["text"] == "Both recent calls completed."
        assert len(harness.fake.bodies("complete")) == 3
        assert len(harness.fake.bodies("tool")) == 3
        assert not any(event["kind"] == "budget" for event in harness.events())
    finally:
        await harness.close()

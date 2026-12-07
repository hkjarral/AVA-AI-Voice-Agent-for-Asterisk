from datetime import datetime, timedelta, timezone
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest

from assistant import dispatcher, registry
from api import live_status, system
from services import call_ava, call_ava_gate, call_ava_tools as phone
from src.core.call_stages import STAGES


@pytest.fixture
def session(tmp_path, monkeypatch):
    state = tmp_path / "admin"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    history = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(history))
    pin = call_ava.read(reveal=True)["pin"]
    grant = call_ava_gate.verify("test-call", "108932", pin)["grant"]
    return phone.PhonePrincipal("test-call", grant), history, state


def test_phone_catalog_is_closed(session):
    principal, _, _ = session
    expected = {"system_health", "list_active_calls", "recent_failures_by_stage", "call_stats"}
    assert {s["function"]["name"] for s in registry.tool_schemas(principal)} == expected
    assert all(registry.permits_tool(principal, tool) == (name in expected)
               for name, tool in registry.REGISTRY.items())


@pytest.mark.asyncio
async def test_only_safe_aggregates_leave_the_phone_adapter(session, monkeypatch):
    principal, history, state = session
    private = ["108932", "fixture-name", "fixture-transcript", "fixture-summary", "fixture-prompt",
               "fixture-provider", "fixture-provider-error"]
    monkeypatch.setattr(live_status, "get_live_status", AsyncMock(return_value={
        "summary": {"state":"ready","error":private[-1]}, "components": {private[-2]:{"details":private}}}))
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value={
        "active_calls": 3, "sessions": [dict(caller=private[0], name=private[1], transcript=private[2])]}))
    now = datetime.now(timezone.utc)
    with sqlite3.connect(history) as db:
        db.execute("CREATE TABLE call_records(start_time TEXT,outcome TEXT,diagnostics_snapshot TEXT, transcript TEXT, routing_method TEXT)")
        stage = {"v":1, "events":{}, "tools":[{"source":"engine","end_ms":12,"status":"failed","name":private[3]}]}
        snapshot = json.dumps({"stage_events":stage, "provider_error":private[-1],"prompt":private[4]})
        db.executemany("INSERT INTO call_records VALUES(?,?,?,?,?)",
                       [(now.isoformat(),"error",snapshot,private[2],None), (now.isoformat(),"completed",None,None,"agent"),
                        (now.isoformat(),"failed",snapshot,private[2],"system_phone"),
                        ((now-timedelta(days=2)).isoformat(),"transferred",None,None,None)])
    results = {name:await dispatcher.call_tool(principal, name, {}) for name in registry.PHONE_TOOLS}
    assert results["system_health"] == {"status":"healthy"}
    assert results["list_active_calls"] == {"available":True,"active_calls":3}
    assert results["call_stats"] == {"total":2,"completed":1,"failed":1,"transferred":0}
    assert set(results["recent_failures_by_stage"]["counts"]) == set(STAGES)
    assert results["recent_failures_by_stage"]["counts"]["tools"] == 1
    assert not any(v in json.dumps(results) for v in private)
    with sqlite3.connect(state / "accounts.db") as db:
        assert db.execute("SELECT count(*) FROM call_ava_tool_audit WHERE outcome='ok' AND caller=? AND call_id=?",
                          ("108932","test-call")).fetchone()[0] == 4


@pytest.mark.asyncio
async def test_rejects_privileged_tools_bad_windows_and_wrong_call(session):
    principal, _, state = session
    for name, args, code in (("propose_setting_change", {}, "forbidden"), ("get_call", {}, "forbidden"),
                             ("outbound_call", {}, "forbidden"), ("call_stats", {"hours":169}, "bad_args"),
                             ("call_stats", {"hours":True}, "bad_args"), ("system_health", {"prompt":"private"}, "bad_args")):
        with pytest.raises(dispatcher.ToolError) as failure:
            await dispatcher.call_tool(principal, name, args)
        assert failure.value.code == code
    with pytest.raises(dispatcher.ToolError, match="forbidden"):
        await phone.execute("system_health", call_id="other",grant=principal.grant,arguments={})
    with sqlite3.connect(state / "accounts.db") as db:
        assert db.execute("SELECT count(*) FROM call_ava_tool_audit WHERE outcome IN ('bad_args','forbidden')").fetchone()[0] == 6
    assert principal.grant.encode() not in (state / "accounts.db").read_bytes()

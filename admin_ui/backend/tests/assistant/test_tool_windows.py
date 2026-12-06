"""Acceptance fixtures for field-aware privacy and bounded model results."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from assistant import registry
from assistant.dispatcher import ToolError, call_tool
from assistant.redaction import redact_for
from assistant.testing import FakePrincipal
from assistant.tools import calls
from src.core.call_history import CallRecord

BASIC = FakePrincipal("calls.read")
CONTENT = FakePrincipal("calls.read", "calls.content")
ID = "deadbeef-cafe-4000-8123-000000012345"
PHONE = "12025550149"


@pytest.mark.parametrize("key", ["call_id","channel_id","other_call_id","provider_instance_id","agent_slug","slug","next_after"])
def test_identifiers_are_not_telephone_fields(key):
    assert redact_for(BASIC,{key:ID})[key] == ID
    # A known stored credential still takes precedence in a routable field.
    assert ID not in str(redact_for(BASIC,{key:ID},source={"api_key":ID}))


@pytest.mark.parametrize("text", [PHONE+".", "x"+PHONE, "_"+PHONE, "number ("+PHONE+").", "tel+1 202 555 0149."])
def test_free_text_boundaries_preserve_punctuation_and_mask_the_number(text):
    result=redact_for(BASIC,{"message":text})["message"]
    assert PHONE not in result and "202 555" not in result
    assert "0149" in result and "••••" in result
    if text.endswith("."):
        assert result.endswith(".")


@pytest.mark.asyncio
async def test_get_call_can_page_what_the_grantee_can_read_without_content_oracle(monkeypatch):
    row=CallRecord(call_id=ID,start_time=datetime.now(timezone.utc),
                   conversation_history=[{"role":"system","content":"internal"},
                       *({"role":"user" if n%2==0 else "assistant","content":f"part {n}"} for n in range(80))])
    store=SimpleNamespace(get_by_call_id=AsyncMock(return_value=row))
    monkeypatch.setattr(calls,"get_call_history_store_async",AsyncMock(return_value=store))
    default=(await call_tool(CONTENT,"get_call",{"call_id":ID}))["call"]
    assert (default["turns_from"],default["turns_total"],default["next_turn"]) == (50,80,None)
    assert len(default["conversation_history"])==30 and default["conversation_history"][0]["content"]=="part 50"
    first=(await call_tool(CONTENT,"get_call",{"call_id":ID,"turns_from":0,"turns_limit":2}))["call"]
    assert first["next_turn"] == 2 and len(first["conversation_history"])==2
    end=(await call_tool(CONTENT,"get_call",{"call_id":ID,"turns_from":100}))["call"]
    assert end["turns_from"]==80 and end["conversation_history"]==[]
    basic=(await call_tool(BASIC,"get_call",{"call_id":ID}))["call"]
    assert basic["call_id"] == ID and "turns_total" not in basic
    store.get_by_call_id.reset_mock()
    with pytest.raises(ToolError,match="forbidden"):
        await call_tool(BASIC,"get_call",{"call_id":ID,"turns_limit":1})
    store.get_by_call_id.assert_not_awaited()


def test_compact_model_payloads_fit_sample_budget_and_show_real_continuation():
    from assistant.model_results import model_result
    now=datetime.now(timezone.utc)
    row=CallRecord(call_id=ID,start_time=now,end_time=now,provider_name="fixture-llm",pipeline_name="stream-asr",
                   context_name="reception",caller_number="••••0149",called_number=None,total_turns=80)
    whole=calls.CallSummary.model_validate(row,from_attributes=True).model_dump(mode="json")
    values={"calls":[dict(whole,call_id=f"call-{k}") for k in range(20)]}
    raw=json.dumps(values,separators=(",",":")).encode()
    compact=model_result("list_calls",values,{})
    data=json.loads(compact)["untrusted_tool_result"]
    assert len(data["calls"])==20 and data["calls"][0]["call_id"]=="call-0"
    assert len(compact.encode())<0.8*len(raw) and "error" not in data
    history=[{"role":"user","content":"Sample caller requests the latest opening time. "*40} for _ in range(30)]
    call={**whole,"conversation_history":history,"turns_from":50,"turns_total":80,"next_turn":None}
    text=model_result("get_call",{"found":True,"call":call},{"call_id":ID})
    win=json.loads(text)["untrusted_tool_result"]["call"]
    assert 0<len(win["conversation_history"])<30
    assert win["next_turn"]==50+len(win["conversation_history"]) and win["turns_total"]==80
    assert "error" not in text
    assert call["next_turn"] is None and len(call["conversation_history"])==30


@pytest.mark.asyncio
async def test_explain_sends_stable_uuid_in_user_prompt_and_uses_its_recorded_stages(monkeypatch, tmp_path):
    from assistant import runtime
    row=CallRecord(call_id=ID,start_time=datetime.now(timezone.utc))
    store=SimpleNamespace(get_by_call_id=AsyncMock(return_value=row))
    monkeypatch.setattr(calls,"get_call_history_store_async",AsyncMock(return_value=store))
    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": True, "provider": "fixture"})
    limits = runtime.AskLimits(tmp_path / "usage.db")
    monkeypatch.setattr(runtime, "AskLimits", lambda: limits)
    requests=[]
    async def scripted(body):
        requests.append(body)
        user=json.loads(next(m["content"] for m in body["messages"] if m["role"]=="user"))
        assert user["call_id"]==ID
        tool_calls=[] if len(requests)>1 else [{"id":"stage-check","name":"get_call_stages","arguments":{"call_id":user["call_id"]}}]
        return {"provider":"fixture","model":"fixture-model","model_binding":"1"*64,
                "message":{"role":"assistant","tool_calls":tool_calls,"content":None if tool_calls else "The available stages were checked."}}
    monkeypatch.setattr(runtime,"_complete",scripted)
    answer=await runtime.ask(BASIC,"Explain this call.",call_id=ID)
    assert len(requests)==2 and answer.model.model=="fixture-model"
    assert answer.tool_trace[0].ok
    assert store.get_by_call_id.await_count >= 1
    assert all(request.args == (ID,) for request in store.get_by_call_id.await_args_list)


@pytest.mark.usefixtures("isolated_read_audit")
def test_versioned_reads_return_authorized_transcript_windows_and_scope_their_discovery(monkeypatch):
    from test_api_v1 import client_for, actor
    row=CallRecord(call_id=ID,start_time=datetime.now(timezone.utc),
                   conversation_history=[{"role":"user","content":f"message {n}"} for n in range(40)])
    store=SimpleNamespace(get_by_call_id=AsyncMock(return_value=row))
    monkeypatch.setattr(calls,"get_call_history_store_async",AsyncMock(return_value=store))
    client=client_for(actor({"calls.read","calls.content"}))
    result=client.get("/api/v1/calls/"+ID,params={"turns_from":3,"turns_limit":2}).json()["call"]
    assert result["next_turn"]==5 and result["turns_total"]==40
    assert result["conversation_history"][-1]["content"]=="message 4"
    viewer=client_for(actor({"calls.read"}))
    assert viewer.get("/api/v1/calls/"+ID,params={"turns_limit":1}).status_code==403
    for key in ("turns_total","turns_limit","turns_from","next_turn"):
        assert key not in viewer.get("/api/v1/openapi.json").text
    assert "turns_from" not in str(next(spec for spec in registry.tool_schemas(BASIC) if spec["function"]["name"]=="get_call"))


@pytest.mark.asyncio
async def test_public_routing_references_with_numeric_suffix_remain_usable(monkeypatch, tmp_path):
    import sqlite3
    from contextlib import closing
    from services.viewer_projection import call_reference

    stable = "desk20261124"
    assert call_reference(stable) == stable
    assert call_reference(PHONE) == "unknown"
    # The engine's call ids: caller channel uniqueid + ':' + 32-hex conversation id.
    engine_id = "1796010993.168:dd55444e03014458bc9f191f305e0854"
    assert call_reference(engine_id) == engine_id
    assert call_reference("1796010993.168") == "1796010993.168"
    assert call_reference("1796010993.168:not-a-conversation") == "unknown"
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path/"agents.db"))
    with closing(sqlite3.connect(tmp_path/"agents.db")) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,display_name TEXT,provider TEXT,"
                   "audio_profile TEXT,is_active INTEGER,is_default INTEGER)")
        db.execute("INSERT INTO agents VALUES(?, 'Operator supplied display', 'local','phone', 1,0)", (stable,))
    actor = FakePrincipal("config.read")
    agents = await call_tool(actor,"list_agents",{})
    assert agents["agents"][0]["slug"] == stable
    assert (await call_tool(actor,"get_agent",{"slug":stable}))["found"]


def test_measured_tool_budget_fits_complete_engine_exchange():
    from uuid import UUID
    from assistant.model_results import DEFAULT_BYTES, model_result
    from assistant.prompts import SYSTEM
    from src.core.assistant_model import _MAX_BODY, _validate

    def encoded(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    instant = datetime(2026, 1, 1, 12, 34, 56, tzinfo=timezone.utc)
    row = CallRecord(call_id=ID, start_time=instant, end_time=instant,
                     provider_name="fixture-realtime", pipeline_name="fixture-streaming",
                     context_name="office-hours", outcome="completed", duration_seconds=145,
                     caller_number="••••0149", total_turns=80, avg_turn_latency_ms=225)
    summary = calls.CallSummary.model_validate(row, from_attributes=True).model_dump(mode="json")
    page = {"calls": [dict(summary, call_id=str(UUID(int=n))) for n in range(20)]}
    history = [{"role": "user" if n % 2 == 0 else "assistant",
                "content": (f"Sample message {n}. I would like to check the published hours "
                            "for the local office. Please confirm when someone will be available. ")*2}
               for n in range(80)]
    def window(turns, start):
        return {"found":True, "call":{**summary, "turns_from":start, "turns_total":80,
                                      "next_turn":None, "conversation_history":turns}}
    whole = window(history,0)
    projected = model_result("get_call",window(history[-30:],50),{"call_id":ID})
    compact = model_result("list_calls",page,{})
    policy = FakePrincipal("calls.read","calls.content","config.read","logs.read")
    schemas = registry.tool_schemas(policy)
    messages = [{"role":"system","content":SYSTEM},{"role":"user","content":"Review the synthetic sample."}]
    for index, (name, value) in enumerate([("list_calls",compact),("get_call",projected)]):
        key = "fixture-" + str(index)
        args = {"call_id":ID} if name=="get_call" else {}
        messages += [{"role":"assistant","content":None,"tool_calls":[{"id":key,"name":name,"arguments":args}]},
                     {"role":"tool","tool_call_id":key,"content":value}]
    request = {"messages":messages,"tools":schemas,"max_tokens":1200,"provider":"fixture"}
    _validate(request)
    measurements = {"full_page":len(encoded(page)), "compact_page":len(compact.encode()),
                    "all_80":len(encoded(whole)), "last_30":len(projected.encode()),
                    "tools":len(schemas),"schemas":len(encoded(schemas)),
                    "complete_request":len(encoded(request))}
    print(json.dumps(measurements, sort_keys=True))
    assert measurements["full_page"] > 7000 and measurements["all_80"] > DEFAULT_BYTES
    assert len(json.loads(projected)["untrusted_tool_result"]["call"]["conversation_history"]) == 30
    assert measurements["last_30"] < DEFAULT_BYTES and measurements["complete_request"] < _MAX_BODY


def test_large_model_revision_keeps_small_sibling_and_marks_long_preview():
    from assistant.model_results import model_result
    revision = {"found": True, "revision": {"changes": [
        {"path":"prompt","before":"synthetic "*4000,"after":"short"},
        {"path":"voice","before":"a","after":"b"}]}}
    result = json.loads(model_result("get_change",revision,{}))["untrusted_tool_result"]
    assert result["truncated"] and result["revision"]["changes"][0]["before"]["truncated"]
    assert result["revision"]["changes"][1] == revision["revision"]["changes"][1]


@pytest.mark.usefixtures("isolated_read_audit")
def test_v1_oversized_turn_is_readable_and_cursor_advances_through_last_turn(monkeypatch):
    from assistant.dispatcher import _MAX_BYTES
    from assistant.model_results import DEFAULT_BYTES, model_result
    from test_api_v1 import actor, client_for

    secret = "private-fixture-reflected-value"
    content = secret + ' 示例。 "ok"\n' * 9000
    safe_text = content.replace(secret, "[REDACTED]")
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    record = CallRecord(call_id=ID, start_time=start, external_metadata={"api_key": secret}, conversation_history=[
        {"role": "user", "content": content, "timestamp": start.timestamp() + 1.25},
        {"role": "assistant", "content": "short reply"},
        {"role": "user", "content": content},
    ])
    store = SimpleNamespace(get_by_call_id=AsyncMock(return_value=record))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    client = client_for(actor({"calls.read", "calls.content"}))

    def page(offset):
        response = client.get(f"/api/v1/calls/{ID}", params={"turns_from": offset})
        assert response.status_code == 200 and len(response.content) <= _MAX_BYTES
        assert secret not in response.text
        return response.json()

    result = page(0)
    assert result["call"]["next_turn"] == 1
    sample, = result["call"]["conversation_history"]
    assert sample["content"] and sample["content"] != safe_text and safe_text.startswith(sample["content"])
    assert sample["truncated"] and sample["original_length"] == len(safe_text)
    assert sample["at_ms"] == 1250 and result["omitted"] == 2
    model_text = model_result("get_call", result, {"call_id": ID})
    assert len(model_text.encode()) <= DEFAULT_BYTES
    preview = json.loads(model_text)["untrusted_tool_result"]["call"]
    assert preview["next_turn"] == 1
    shortened, = preview["conversation_history"]
    assert shortened["truncated"] and shortened["original_length"] == len(safe_text)
    assert shortened["at_ms"] == 1250 and safe_text.startswith(shortened["content"])
    middle = page(1)["call"]
    assert middle["next_turn"] == 2 and middle["conversation_history"][0]["content"] == "short reply"
    last = page(2)["call"]
    assert last["next_turn"] is None and last["conversation_history"][0]["original_length"] == len(safe_text)


@pytest.mark.asyncio
async def test_stored_transcript_observations_have_call_relative_ms_only_when_known(tmp_path, monkeypatch):
    from datetime import timedelta
    from src.core.call_history import CallHistoryStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    store = CallHistoryStore(str(tmp_path / "fixture-calls.db"))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    start = datetime(2026, 1, 1, 2, tzinfo=timezone(timedelta(hours=2)))
    observed = start + timedelta(seconds=2, milliseconds=375)
    stamps = [start.timestamp(), observed.timestamp(), str(int(observed.timestamp() * 1000)),
              observed.isoformat(), None, False, "invalid", "2026-01-01T00:01:00", start.timestamp() - 1]
    history = [{"role": "assistant", "content": "sample", "timestamp": stamp, "private_metadata": "hidden"}
               for stamp in stamps]
    assert await store.save(CallRecord(call_id=ID, start_time=start, end_time=observed, conversation_history=history))
    result = (await call_tool(CONTENT, "get_call", {"call_id": ID}))["call"]["conversation_history"]
    assert [turn["at_ms"] for turn in result] == [0, 2375, 2375, 2375, None, None, None, None, None]
    assert all("timestamp" not in turn and "private_metadata" not in turn for turn in result)
    assert "conversation_history" not in (await call_tool(BASIC, "get_call", {"call_id": ID}))["call"]

"""Synthetic installation for catalog and primitive tests. Every source stays local.

Canaries: SECRET appears only in secret-class or dropped source fields; caller
numbers use the 555-01xx fixture range and must reach viewers masked.
"""
from datetime import datetime, timedelta, timezone
import sqlite3
from contextlib import closing

import pytest_asyncio

from services.accounts import ROLE_CAPABILITIES
from services.principal import Principal
from src.core.call_history import CallHistoryStore, CallRecord

SECRET = "sk-fixturecanary0123456789abcdefABCDEF"
PROMPT = "prompt canary text that never leaves the agents table"
NUMBERS = ("+12025550141", "+12025550142", "+12025550143")
NOW = datetime.now(timezone.utc)

ADMIN = Principal("user", "admin-1", "admin", ROLE_CAPABILITIES["admin"], True)
VIEWER = Principal("user", "viewer-1", "viewer", ROLE_CAPABILITIES["viewer"], False)


def _snapshot():
    return {"summary": {"state": "ready"}, "generated_at": NOW.isoformat(), "components": {
        "ai_engine": {"state": "ready", "details": {"token": SECRET, "providers": {}}},
        "sessions": {"state": "ready", "freshness": "fresh", "details": {"active_calls": 1}},
        "asterisk": {"state": "degraded", "detail": "password=" + SECRET}}}


CONFIG = {"providers": {"openai_realtime": {"enabled": True, "api_key": SECRET, "voice": "alloy"},
                        "local_stt": {"enabled": True, "type": "local"}},
          "pipelines": {"local_only": {"stt": "local_stt", "llm": "local_llm", "tts": "local_tts"}}}


@pytest_asyncio.fixture
async def site(tmp_path, monkeypatch):
    from api import calls as calls_api, config as config_api, live_status, system
    from catalog.adapters import knowledge as knowledge_adapter
    from services import connection_check, dashboard, notices

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    from services.accounts import AccountStore
    AccountStore()
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    history = tmp_path / "call_history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(history))
    agents = tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(agents))
    with closing(sqlite3.connect(agents)) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,display_name TEXT,provider TEXT,voice TEXT,audio_profile TEXT,"
                   "is_active INTEGER,is_default INTEGER,prompt TEXT,greeting TEXT,tools_json TEXT)")
        db.execute("INSERT INTO agents VALUES('desk','Front Desk','openai_realtime','alloy','telephony',1,1,?,?,?)",
                   (PROMPT, PROMPT, '{"api_key": "%s"}' % SECRET))
    store = CallHistoryStore(str(history))
    for index, (call_id, hours, outcome, routing) in enumerate([
            ("call-a", 2, "completed", "ai_agent"), ("call-b", 3, "error", "ai_agent"),
            ("call-c", 4, "abandoned", "ai_agent"), ("system-1", 1, "completed", "system_phone")]):
        start = NOW - timedelta(hours=hours)
        record = CallRecord(
            call_id=call_id, start_time=start, end_time=start + timedelta(seconds=30 + index),
            context_name="desk" if index != 1 else "Front Desk", routing_method=routing,
            provider_name="openai_realtime", outcome=outcome, duration_seconds=30 + index,
            caller_number=NUMBERS[index % 3], caller_name="Fixture Caller", called_number=NUMBERS[0],
            error_message="provider rejected key " + SECRET if outcome == "error" else None,
            conversation_history=[{"role": "user", "content": "call me at 202-555-0143"}],
            call_metadata={"trunk": "fixture-trunk"} if index == 0 else {"note": SECRET},
            diagnostics_snapshot={"private": SECRET}, tool_calls=[{"name": "lookup", "args": SECRET}])
        assert await store.save(record, turns=[{"turn_index": t, "stack": "fixture", "total_ms": 100.0 * (t + 1)}
                                               for t in range(3)])
    monkeypatch.setattr(calls_api, "_get_call_history_store", lambda: store)

    async def sessions():
        return {"active_calls": 1, "sessions": []}

    async def health():
        return {"ai_engine": {"status": "connected", "token": SECRET}, "local_ai_server": {"status": "error", "error": SECRET}}

    async def report():
        return connection_check.Report(
            checks=[connection_check.Check(id="asterisk_connected", title="Asterisk", status="pass",
                                           detail="Connected", fix="None", source="ari")], ports=[])

    async def snapshot():
        return _snapshot()

    async def cached():
        return []

    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", sessions)
    monkeypatch.setattr(system, "get_system_health", health)
    monkeypatch.setattr(connection_check, "report", report)
    monkeypatch.setattr(connection_check, "cached_checks", cached)
    monkeypatch.setattr(live_status, "get_live_status", snapshot)
    monkeypatch.setattr(notices, "_live_status", snapshot, raising=False)
    monkeypatch.setattr(notices, "_cached_update_status", lambda: (None, None), raising=False)
    monkeypatch.setattr(config_api, "_read_merged_config_dict", lambda: CONFIG)
    monkeypatch.setattr(dashboard, "effective_config", lambda: CONFIG)
    monkeypatch.setattr(knowledge_adapter, "_tree", lambda: {
        "folders": ["General"], "entries": [{"path": "General/hours.md", "folder": "General", "title": "Hours",
                                              "size": 10, "mtime_ns": 1}]})
    return store

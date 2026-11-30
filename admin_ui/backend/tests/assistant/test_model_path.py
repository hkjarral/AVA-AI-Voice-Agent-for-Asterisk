"""Assistant model path: status parity with the engine, listing, quick check, selection and key setup."""
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import assistant, config
from services import assistant_models
from services.principal import get_principal
from src.config import AppConfig
from src.core.assistant_providers import _choices, qualification_id

ROOT = Path(__file__).resolve().parents[4]
KEY = "fixture-assistant-key-7d1c"
OPENAI = {"type": "openai", "enabled": True, "capabilities": ["llm"], "chat_base_url": "https://api.openai.com/v1",
          "chat_model": "gpt-6-luna", "api_key": KEY}


def client():
    app = FastAPI()
    app.include_router(assistant.ask_router)
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(kind="user", is_admin=True, id="admin-fixture")
    return TestClient(app)


def vendor(monkeypatch, handler):
    """Route every probe through a fake vendor; returns the list of requests seen."""
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)
    monkeypatch.setattr(assistant_models, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(record), timeout=10.0, follow_redirects=False))
    return seen


def listing(*ids, status=200):
    return lambda request: httpx.Response(status, json={"data": [{"id": i} for i in ids]})


@pytest.mark.parametrize("assistant_section, expected, override", [
    ({"enabled": True, "provider": "openai_llm"}, "gpt-6-luna", False),
    ({"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna-mini"}, "gpt-6-luna-mini", True),
    ({"enabled": True, "provider": "openai_llm", "model": "unlisted-model"}, "unlisted-model", True),
])
def test_status_model_matches_engine_effective_model(monkeypatch, assistant_section, expected, override):
    conf = {"providers": {"openai_llm": dict(OPENAI)}, "operator_assistant": assistant_section}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: conf)
    monkeypatch.setattr("services.pairing_checks.model_loopback_targets", lambda path: True)
    status = client().get("/api/assistant/status").json()
    engine = _choices(SimpleNamespace(providers=conf["providers"],
                                      operator_assistant=AppConfig.model_fields["operator_assistant"].annotation(**assistant_section)))[0]
    assert status["model"] == engine.model == expected
    assert status["model_override"] is override
    from assistant.settings import settings
    assert settings(include_model=True)["qualification"] == qualification_id(
        engine.kind, engine.endpoint, engine.provider, engine.model)
    assert KEY not in json.dumps(status)


def test_status_lists_ineligible_text_entries_with_first_reason(monkeypatch, tmp_path):
    providers = {
        "openai_llm": dict(OPENAI),
        "google_llm": {"type": "google", "use_realtime": True, "llm_model": "gemini-3.8-flash"},
        "live_llm": {**OPENAI, "use_realtime": True, "tools_enabled": False},
        "groq_llm": {**OPENAI, "tools_enabled": False},
        "empty_llm": {**OPENAI, "chat_model": ""},
        "telnyx_llm": {**OPENAI, "type": "telnyx"},
        "off_llm": {"type": "openai", "enabled": False, "chat_model": "fixture"},
        "spare_llm": {"type": "google", "enabled": False, "api_key": "${SPARE_GOOGLE_KEY}", "llm_model": "fixture"},
        "used_llm": {**OPENAI, "enabled": False, "tools_enabled": False},
        "openai_tts": {"type": "openai", "capabilities": ["tts"]},
    }
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": providers})
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    (tmp_path / ".env").write_text("SPARE_GOOGLE_KEY=fixture-google-env\n")
    monkeypatch.delenv("OFF_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr("services.pairing_checks.model_loopback_targets", lambda path: True)
    status = client().get("/api/assistant/status").json()
    assert status["providers"] == ["openai_llm"]
    assert status["ineligible"] == [
        {"provider": "google_llm", "reason": "google"}, {"provider": "live_llm", "reason": "realtime"},
        {"provider": "groq_llm", "reason": "no_tools"}, {"provider": "empty_llm", "reason": "no_model"},
        {"provider": "telnyx_llm", "reason": "unsupported_type"},
        {"provider": "spare_llm", "reason": "google", "reuse_as": "gemini", "reuse_from": "spare_llm"},
        {"provider": "used_llm", "reason": "no_tools"}]
    assert "fixture-google-env" not in json.dumps(status)


def test_status_hides_model_from_non_admin(monkeypatch):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(OPENAI)}})
    app = FastAPI()
    app.include_router(assistant.ask_router)
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(kind="user", is_admin=False)
    body = TestClient(app).get("/api/assistant/status").json()
    assert "model" not in body and "model_override" not in body and "ineligible" not in body


OPENAI_IDS = [
    "gpt-6-luna", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-4.1", "gpt-4.1-2025-04-14", "gpt-4.1-mini", "gpt-4o",
    "gpt-4o-2024-08-06", "gpt-4o-mini", "gpt-4-0613", "gpt-4", "chatgpt-4o-latest", "o3", "o4-mini",
    "o4-mini-2025-04-16", "gpt-realtime-2.1", "gpt-realtime-2.1-mini", "gpt-transcribe", "gpt-4o-transcribe",
    "gpt-4o-mini-tts", "whisper-1", "tts-1", "tts-1-hd", "text-embedding-3-small", "text-embedding-3-large",
    "gpt-image-1", "dall-e-3", "omni-moderation-latest", "sora-2", "gpt-4o-search-preview", "computer-use-preview",
    "babbage-002", "gpt-audio",
]


def test_openai_listing_keeps_chat_models_and_puts_snapshots_and_retired_last(monkeypatch):
    assert len(OPENAI_IDS) == 33
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(OPENAI)}})
    vendor(monkeypatch, listing(*OPENAI_IDS))
    body = client().get("/api/assistant/models", params={"provider": "openai_llm"}).json()
    rows = {m["id"]: m for m in body["models"]}
    assert [m["id"] for m in body["models"]] == [
        "gpt-6-luna", "gpt-6.2-astra", "gpt-6.2-sol", "chatgpt-4o-latest", "gpt-4", "gpt-4.1", "gpt-4.1-mini",
        "o3", "o4-mini",
        "gpt-4o-mini", "gpt-4o", "gpt-4o-2024-08-06", "gpt-4-0613", "gpt-4.1-2025-04-14", "o4-mini-2025-04-16"]
    assert body["hidden_count"] == 6
    assert rows["gpt-4.1-2025-04-14"]["snapshot"] is True and rows["gpt-4.1"]["snapshot"] is False
    assert rows["gpt-4o"]["retired"] is True and rows["gpt-4o"]["snapshot"] is False
    assert rows["gpt-4o-2024-08-06"] == {**rows["gpt-4o-2024-08-06"], "retired": True, "snapshot": True}
    assert rows["gpt-6-luna"]["note"] and not rows["gpt-6-luna"]["snapshot"]


def test_other_vendors_apply_only_the_non_chat_denylist():
    ids = ["llama-3.3-70b", "whisper-large-v3", "nomic-embed-text", "qwen3-tts", "my-model-2025-01-01", "my-model"]
    rows, hidden = assistant_models.ordered_rows(ids, None)
    assert [r["id"] for r in rows] == ["llama-3.3-70b", "my-model", "my-model-2025-01-01"] and hidden == 1
    lone, hidden = assistant_models.ordered_rows(["solo-2025-01-01"], None)
    assert lone[0]["snapshot"] is False and hidden == 0


def test_models_lists_catalog_first_then_alphabetical(monkeypatch):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(OPENAI)}})
    seen = vendor(monkeypatch, listing("gpt-zeta", "gpt-6.2-sol", "gpt-alpha", "gpt-6-luna"))
    body = client().get("/api/assistant/models", params={"provider": "openai_llm"}).json()
    assert body["source"] == "vendor" and body["error"] is None
    assert [m["id"] for m in body["models"]] == ["gpt-6-luna", "gpt-6.2-sol", "gpt-alpha", "gpt-zeta"]
    luna, sol, alpha = body["models"][:3]
    assert luna["tools"] is True and luna["note"] and sol["tools"] is False and alpha == {
        "id": "gpt-alpha", "note": None, "tools": None, "deprecated": False, "retired": False, "snapshot": False}
    assert seen[0].headers["Authorization"] == f"Bearer {KEY}" and KEY not in json.dumps(body)


@pytest.mark.parametrize("entry, handler, code, requests", [
    (OPENAI, listing(status=401), "rejected", 1),
    (OPENAI, listing(status=500), "unreachable", 1),
    ({**OPENAI, "chat_base_url": "http://169.254.169.254/v1"}, listing("gpt-6-luna"), "invalid", 0),
    ({**OPENAI, "chat_base_url": "http://8.8.8.8/v1"}, listing("gpt-6-luna"), "invalid", 0),
    (OPENAI, lambda request: httpx.Response(302, headers={"Location": "https://elsewhere.invalid"}), "invalid", 1),
])
def test_models_fall_back_to_static_catalog(monkeypatch, entry, handler, code, requests):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(entry)}})
    seen = vendor(monkeypatch, handler)
    body = client().get("/api/assistant/models", params={"provider": "openai_llm"}).json()
    assert body["source"] == "static" and body["error"]["code"] == code
    # Only a recognised vendor host has a static catalog to fall back to.
    known = entry["chat_base_url"] == OPENAI["chat_base_url"]
    assert [m["id"] for m in body["models"]][:1] == (["gpt-6-luna"] if known else [])
    assert KEY not in json.dumps(body) and len(seen) == requests


def test_models_for_unknown_provider_report_invalid(monkeypatch):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {}})
    body = client().get("/api/assistant/models", params={"provider": "missing_llm"}).json()
    assert body["source"] == "static" and body["models"] == [] and body["error"]["code"] == "invalid"


def test_ollama_lists_local_models_with_tool_support(monkeypatch):
    entry = {"type": "ollama", "base_url": "http://127.0.0.1:11434", "model": "llama3.2"}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"ollama_llm": entry}})
    seen = vendor(monkeypatch, lambda request: httpx.Response(200, json={"models": [{"name": "phi3"}, {"name": "llama3.2"}]}))
    body = client().get("/api/assistant/models", params={"provider": "ollama_llm"}).json()
    assert body["source"] == "local" and seen[0].url.path == "/api/tags"
    assert [(m["id"], m["tools"]) for m in body["models"]] == [("llama3.2", True), ("phi3", False)]


def test_quick_check_uses_two_bounded_requests_and_stores_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(OPENAI)}})
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    from assistant import gate
    from assistant.limits import AskLimits
    monkeypatch.setattr(assistant, "AskLimits", lambda: AskLimits(tmp_path / "usage.db"))

    def handler(request):
        if request.method == "GET":
            return listing("gpt-6-luna")(request)
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}]}}]})
    seen = vendor(monkeypatch, handler)
    body = client().post("/api/assistant/models/check", json={"provider": "openai_llm", "model": "gpt-6-luna"}).json()
    assert body["ok"] is True and body["listed"] is True and body["tool_call"] is True and body["error"] is None
    assert len(seen) == 2
    payload = json.loads(seen[1].content)
    assert [t["function"]["name"] for t in payload["tools"]] == ["ping"]
    assert payload.get("max_completion_tokens", payload.get("max_tokens")) <= 64
    assert not gate._path().exists()


def test_quick_check_reports_unlisted_and_no_tool_call(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(OPENAI)}})
    from assistant.limits import AskLimits
    monkeypatch.setattr(assistant, "AskLimits", lambda: AskLimits(tmp_path / "usage.db"))
    seen = vendor(monkeypatch, listing("gpt-6-luna"))
    body = client().post("/api/assistant/models/check", json={"provider": "openai_llm", "model": "other-model"}).json()
    assert body == {"ok": False, "listed": False, "tool_call": None, "latency_ms": None,
                    "error": {"code": "not_listed", "message": body["error"]["message"]}}
    assert len(seen) == 1

    def plain(request):
        if request.method == "GET":
            return listing("gpt-6-luna")(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "pong"}}]})
    vendor(monkeypatch, plain)
    body = client().post("/api/assistant/models/check", json={"provider": "openai_llm", "model": "gpt-6-luna"}).json()
    assert body["ok"] is False and body["tool_call"] is False and body["error"]["code"] == "no_tool_call"


def test_quick_check_respects_request_limit(monkeypatch):
    from assistant.limits import Limited
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": {"openai_llm": dict(OPENAI)}})

    class Full:
        def acquire(self, user):
            raise Limited
    monkeypatch.setattr(assistant, "AskLimits", Full)
    response = client().post("/api/assistant/models/check", json={"provider": "openai_llm", "model": "gpt-6-luna"})
    assert response.status_code == 429


@pytest.fixture
def files(tmp_path, monkeypatch):
    """Real base config, a temporary local override, secrets and history."""
    local = tmp_path / "ai-agent.local.yaml"
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(ROOT / "config/ai-agent.yaml"))
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(local))
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setattr(config, "PROVIDER_SECRETS_ROOT", str(tmp_path / "secrets/providers"))
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    (tmp_path / ".env").write_text("OPENAI_API_KEY=fixture-env-key\nGROQ_API_KEY=fixture-env-key\n")
    from api import system
    restart = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(system, "restart_container", restart)
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value=IDLE))
    monkeypatch.setattr(assistant_models, "_restart", {"task": None, "started_at": None, "outcome": None})
    reload = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(system, "reload_ai_engine", reload)
    return SimpleNamespace(root=tmp_path, local=local, restart=restart, reload=reload)


IDLE = {"active_calls": 0, "active_sessions": 0, "asterisk_channels": 0}


def write_local(files, document):
    files.local.write_text(yaml.safe_dump(document, sort_keys=False))


def history_summaries():
    from services.revisions import RevisionStore
    return [rev.summary for rev in RevisionStore().list()]


def test_selection_writes_override_with_history_and_hot_reload(files, monkeypatch):
    write_local(files, {"providers": {"openai_llm": {**OPENAI, "api_key": "${OPENAI_API_KEY}"}}})
    vendor(monkeypatch, listing("gpt-6-luna", "gpt-6-luna-mini"))
    response = client().put("/api/assistant/selection",
                            json={"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna-mini"})
    assert response.status_code == 200, response.text
    assert response.json() == {"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna-mini",
                               "apply": {"hot_reload": True, "restart_required": False}}
    saved = yaml.safe_load(files.local.read_text())["operator_assistant"]
    assert saved == {"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna-mini"}
    assert "Assistant model changed" in history_summaries()
    files.reload.assert_awaited_once()
    files.restart.assert_not_awaited()


@pytest.mark.parametrize("body", [
    {"enabled": True, "provider": "openai_llm", "model": "not-offered"},
    {"enabled": True, "provider": "missing_llm", "model": None},
])
def test_selection_refuses_unlisted_model_or_unknown_provider(files, monkeypatch, body):
    write_local(files, {"providers": {"openai_llm": {**OPENAI, "api_key": "${OPENAI_API_KEY}"}}})
    before = files.local.read_text()
    vendor(monkeypatch, listing("gpt-6-luna"))
    response = client().put("/api/assistant/selection", json=body)
    assert response.status_code == 409 and response.json() == {"detail": "not_eligible"}
    assert files.local.read_text() == before


def test_selection_shape_is_validated(files):
    response = client().put("/api/assistant/selection", json={"enabled": True, "provider": "openai_llm", "model": "bad model"})
    assert response.status_code == 422


def test_groq_selection_turns_on_tools_and_restarts(files, monkeypatch):
    groq = {"type": "openai", "enabled": True, "capabilities": ["llm"], "tools_enabled": False,
            "chat_base_url": "https://api.groq.com/openai/v1", "chat_model": "openai/gpt-oss-20b",
            "api_key": "${GROQ_API_KEY}"}
    write_local(files, {"providers": {"groq_llm": groq}})
    vendor(monkeypatch, listing("openai/gpt-oss-20b"))
    response = client().put("/api/assistant/selection", json={"enabled": True, "provider": "groq_llm", "model": None})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["apply"]["restart_required"] is True
    assert body["restart"] == {"required": True, "started": True, "waiting_for_calls": 0, "reason": None}
    saved = yaml.safe_load(files.local.read_text())
    assert saved["providers"]["groq_llm"]["tools_enabled"] is True
    assert saved["operator_assistant"]["provider"] == "groq_llm"


def test_restart_waits_for_active_calls(files, monkeypatch):
    from api import system
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value={**IDLE, "asterisk_channels": 1}))
    write_local(files, {})
    vendor(monkeypatch, listing("deepseek-flash"))
    body = client().post("/api/assistant/keys", json={"vendor": "deepseek", "api_key": KEY}).json()
    assert body["restart"] == {"required": True, "started": False, "waiting_for_calls": 1, "reason": "active_calls"}
    files.restart.assert_not_awaited()


@pytest.mark.parametrize("stats", [None, {}, {"active_calls": "0"}, {"active_calls": True}])
def test_restart_never_starts_when_engine_activity_is_unknown(files, monkeypatch, stats):
    from api import system
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value=stats))
    body = client().post("/api/assistant/restart").json()
    assert body == {"required": True, "started": False, "waiting_for_calls": None, "reason": "unavailable"}
    files.restart.assert_not_awaited()


def test_restart_retry_starts_once_idle_and_reports_outcome(files, monkeypatch):
    import time
    from api import system
    stats = AsyncMock(return_value={**IDLE, "active_calls": 2, "active_sessions": 2})
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", stats)
    with client() as c:
        assert c.get("/api/assistant/restart").json() == {"pending": False, "last": {"started_at": None, "outcome": None}}
        assert c.post("/api/assistant/restart").json()["reason"] == "active_calls"
        files.restart.assert_not_awaited()
        stats.return_value = IDLE
        assert c.post("/api/assistant/restart").json() == {
            "required": True, "started": True, "waiting_for_calls": 0, "reason": None}
        for _ in range(50):
            state = c.get("/api/assistant/restart").json()
            if not state["pending"]:
                break
            time.sleep(0.02)
        assert state["last"]["outcome"] == "done" and state["last"]["started_at"]
        files.restart.assert_awaited_once_with("ai_engine")
        files.restart.side_effect = RuntimeError("engine restart failed")
        assert c.post("/api/assistant/restart").json()["started"] is True
        for _ in range(50):
            state = c.get("/api/assistant/restart").json()
            if not state["pending"]:
                break
            time.sleep(0.02)
        assert state == {"pending": False, "last": {"started_at": state["last"]["started_at"], "outcome": "failed"}}


def test_restart_is_not_started_twice_while_pending(files, monkeypatch):
    import asyncio

    async def scenario():
        gate = asyncio.Event()

        async def slow(name):
            await gate.wait()
            return {"status": "success"}
        files.restart.side_effect = slow
        first = await assistant_models.start_engine_restart()
        second = await assistant_models.start_engine_restart()
        assert first["started"] and second["started"] and assistant_models.restart_pending()
        gate.set()
        await assistant_models._restart["task"]
        assert files.restart.await_count == 1 and assistant_models.restart_status()["last"]["outcome"] == "done"
    asyncio.run(scenario())


@pytest.mark.parametrize("body", [
    {"enabled": False, "provider": "openai_llm", "model": "gpt-6-luna"},
    {"enabled": False, "provider": None, "model": None},
])
def test_disabling_works_while_vendor_is_unreachable(files, monkeypatch, body):
    write_local(files, {"providers": {"openai_llm": {**OPENAI, "api_key": "${OPENAI_API_KEY}"}},
                        "operator_assistant": {"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna"}})

    def down(request):
        raise httpx.ConnectTimeout("offline")
    seen = vendor(monkeypatch, down)
    response = client().put("/api/assistant/selection", json=body)
    assert response.status_code == 200, response.text
    saved = yaml.safe_load(files.local.read_text())["operator_assistant"]
    assert saved == {"enabled": False, "provider": "openai_llm", "model": "gpt-6-luna"}
    assert not seen and "Assistant model changed" in history_summaries()


def test_enabling_requires_a_provider(files):
    response = client().put("/api/assistant/selection", json={"enabled": True, "provider": None, "model": None})
    assert response.status_code == 422


def test_add_key_moves_secret_and_never_echoes_it(files, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    write_local(files, {})
    seen = vendor(monkeypatch, listing("deepseek-v4-pro", "deepseek-flash"))
    first = client().post("/api/assistant/keys", json={"vendor": "deepseek", "api_key": KEY})
    second = client().post("/api/assistant/keys", json={"vendor": "deepseek", "api_key": KEY})
    assert first.status_code == 200, first.text
    # The shipped base config already defines deepseek_llm, so the new entry is numbered.
    assert first.json() == {"provider": "deepseek_2_llm", "chat_base_url": "https://api.deepseek.com",
                            "chat_model": "deepseek-flash",
                            "restart": {"required": True, "started": True, "waiting_for_calls": 0, "reason": None}}
    assert second.json()["provider"] == "deepseek_3_llm"
    assert seen[0].url == "https://api.deepseek.com/models"
    saved = yaml.safe_load(files.local.read_text())["providers"]["deepseek_2_llm"]
    assert "api_key" not in saved and saved["api_key_file"].endswith("deepseek_2_llm/api-key")
    assert saved["tools_enabled"] is True and saved["capabilities"] == ["llm"] and saved["type"] == "openai"
    secret = files.root / "secrets/providers/deepseek_2_llm/api-key"
    assert secret.read_text().strip() == KEY
    assert KEY not in first.text + second.text + caplog.text
    for path in files.root.rglob("*"):
        if path.is_file() and path.parent.parent != files.root / "secrets/providers":
            assert KEY.encode() not in path.read_bytes(), path
    assert "Configuration saved" in history_summaries()


def test_rejected_key_writes_nothing(files, monkeypatch):
    write_local(files, {})
    before = files.local.read_text()
    vendor(monkeypatch, listing(status=401))
    response = client().post("/api/assistant/keys", json={"vendor": "openai", "api_key": KEY})
    assert response.status_code == 409 and response.json() == {"detail": "key_rejected"}
    assert files.local.read_text() == before and not (files.root / "secrets").exists()
    files.restart.assert_not_awaited()


def test_other_vendor_requires_base_url_and_names_by_label(files, monkeypatch):
    write_local(files, {})
    assert client().post("/api/assistant/keys", json={"vendor": "other", "api_key": KEY}).status_code == 422
    assert client().post("/api/assistant/keys", json={"vendor": "openai", "api_key": KEY,
                                                      "base_url": "https://api.openai.com/v1"}).status_code == 422
    monkeypatch.setattr("services.provider_validation.socket.getaddrinfo",
                        lambda *args, **kwargs: [(None, None, None, None, ("8.8.8.8", 443))])
    vendor(monkeypatch, listing("model-b", "model-a"))
    response = client().post("/api/assistant/keys", json={"vendor": "other", "api_key": KEY,
                                                          "base_url": "https://llm.example.test/v1", "label": "My Lab"})
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "my_lab_llm" and response.json()["chat_model"] == "model-a"


def test_catalog_marks_unconfirmed_tool_support_and_has_no_static_openrouter_models():
    assert assistant_models.catalog_models("openrouter") == []
    rows, _ = assistant_models.ordered_rows(["grok-4.7"], "xai")
    assert rows[0]["tools"] is None and rows[0]["note"]


def test_gemini_reuses_the_google_key_reference_without_reading_or_moving_it(files, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "fixture-google-env-key"
    (files.root / ".env").write_text(f"GOOGLE_API_KEY={secret}\n")
    write_local(files, {"providers": {"google_llm": {"type": "google", "enabled": False,
                                                     "api_key": "${GOOGLE_API_KEY}", "llm_model": "gemini-3.8-flash"}}})
    seen = vendor(monkeypatch, listing("gemini-3.8-flash", "gemini-3.1-flash-lite"))
    status = client().get("/api/assistant/status")
    assert {"provider": "google_llm", "reason": "google", "reuse_as": "gemini",
            "reuse_from": "google_llm"} in status.json()["ineligible"]
    response = client().post("/api/assistant/keys", json={"vendor": "gemini", "reuse_from": "google_llm"})
    assert response.status_code == 200, response.text
    assert response.json() == {"provider": "gemini_llm",
                               "chat_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                               "chat_model": "gemini-3.1-flash-lite",
                               "restart": {"required": True, "started": True, "waiting_for_calls": 0, "reason": None}}
    assert seen[-1].url == "https://generativelanguage.googleapis.com/v1beta/openai/models"
    assert seen[-1].headers["Authorization"] == f"Bearer {secret}"
    saved = yaml.safe_load(files.local.read_text())["providers"]["gemini_llm"]
    assert saved == {"type": "openai", "capabilities": ["llm"], "enabled": True, "tools_enabled": True,
                     "chat_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                     "chat_model": "gemini-3.1-flash-lite", "api_key": "${GOOGLE_API_KEY}"}
    assert not (files.root / "secrets").exists()
    assert secret not in status.text + response.text + caplog.text
    for path in files.root.rglob("*"):
        if path.is_file() and path.name != ".env":
            assert secret.encode() not in path.read_bytes(), path


@pytest.mark.parametrize("body", [
    {"vendor": "gemini", "reuse_from": "google_llm", "api_key": KEY},
    {"vendor": "openai", "reuse_from": "google_llm"},
    {"vendor": "gemini"},
])
def test_reuse_request_shape(files, body):
    assert client().post("/api/assistant/keys", json=body).status_code == 422


def test_reuse_needs_a_google_key_reference(files, monkeypatch):
    (files.root / ".env").write_text("GOOGLE_API_KEY=fixture-google-env-key\n")
    write_local(files, {"providers": {"spare_llm": {"type": "google", "enabled": False, "llm_model": "gemini-3.8-flash"},
                                      "openai_llm": {**OPENAI, "api_key": "${GOOGLE_API_KEY}"}}})
    seen = vendor(monkeypatch, listing("gemini-3.8-flash"))
    for source in ("spare_llm", "openai_llm", "missing_llm"):
        response = client().post("/api/assistant/keys", json={"vendor": "gemini", "reuse_from": source})
        assert response.status_code == 422, source
    assert not seen


def test_gemini_listing_drops_audio_image_live_and_robotics_models():
    ids = ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash-native-audio-preview", "gemini-3-flash-tts",
           "gemini-3-flash-image", "nano-banana-pro-preview", "gemini-robotics-er-1.5-preview",
           "gemini-2.5-computer-use-preview", "gemini-3.8-live", "omni-voice-preview", "gemini-transcribe",
           "gemini-embedding-001", "gemini-pro-latest", "gemma-4-27b-it"]
    rows, hidden = assistant_models.ordered_rows(ids, "gemini")
    assert [r["id"] for r in rows] == ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-pro-latest", "gemma-4-27b-it"]
    assert rows[0]["note"] == "Verified tool calls. Fast." and hidden == 0


def test_agent_switch_defaults_off_and_persists_through_the_config_write_path(files, monkeypatch):
    write_local(files, {"operator_assistant": {"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna"}})
    assert client().get("/api/assistant/agent").json() == {"enabled": False}
    response = client().put("/api/assistant/agent", json={"enabled": True})
    assert response.status_code == 200, response.text
    assert response.json() == {"enabled": True, "apply": {"hot_reload": True, "restart_required": False}}
    saved = yaml.safe_load(files.local.read_text())["operator_assistant"]
    # The model choice is kept; only the agent switch changes.
    assert saved == {"enabled": True, "provider": "openai_llm", "model": "gpt-6-luna", "agent": {"enabled": True}}
    assert "AVA agent turned on for chat answers" in history_summaries()
    assert client().get("/api/assistant/agent").json() == {"enabled": True}
    client().put("/api/assistant/agent", json={"enabled": False})
    assert yaml.safe_load(files.local.read_text())["operator_assistant"]["agent"] == {"enabled": False}
    assert client().get("/api/assistant/agent").json() == {"enabled": False}
    files.restart.assert_not_awaited()


@pytest.mark.parametrize("body", [{"enabled": "yes"}, {}, {"enabled": True, "budget": {}}])
def test_agent_switch_shape_is_validated(files, body):
    assert client().put("/api/assistant/agent", json=body).status_code == 422

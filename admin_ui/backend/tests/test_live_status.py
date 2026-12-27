import asyncio
import json
import sys
from pathlib import Path

import pytest
from admin_session_fixture import authorize_admin
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from api import live_status  # noqa: E402
from services.status_hub import StatusHub, component  # noqa: E402


def _sample_results():
    return {
        "health": {
            "ai_engine": {
                "status": "connected",
                "details": {
                    "status": "healthy",
                    "ari_connected": True,
                    "audio_transport": "audiosocket",
                    "active_calls": 0,
                    "active_sessions": 0,
                    "asterisk_channels": 0,
                    "providers": {
                        "openai_realtime": {"ready": True},
                        "google_live": {"ready": False, "reason": "missing_config"},
                    },
                    "pipelines": {"local_hybrid": {"stt": "local_stt"}},
                },
            },
            "local_ai_server": {
                "status": "connected",
                "details": {
                    "models": {
                        "stt": {"loaded": False},
                        "llm": {"loaded": False},
                        "tts": {"loaded": False},
                    },
                    "config": {
                        "runtime_mode": "minimal",
                        "degraded": True,
                        "startup_errors": {
                            "stt": "model missing",
                            "tts": "model missing",
                        },
                    },
                    "gpu": {"runtime_usable": False},
                },
            },
        },
        "sessions": {"active_calls": 0, "sessions": [], "reachable": True},
        "directories": {
            "overall": "error",
            "checks": {
                "media_dir_configured": {
                    "status": "error",
                    "message": "AST_MEDIA_DIR not set in environment",
                },
                "host_directory": {"status": "ok", "message": "Directory exists and is writable"},
            },
        },
        "platform": {
            "summary": {
                "ready": True,
                "passed": 5,
                "total_checks": 5,
                "warnings": 0,
                "errors": 0,
            },
            "checks": [],
        },
        "asterisk": {"live": {"ari_reachable": True, "app_registered": True}},
        "metrics": {"cpu": {"percent": 1.0}},
    }


def test_normalize_probe_results_keeps_degraded_dimensions_separate():
    components = live_status.normalize_probe_results(_sample_results())

    assert components["ai_engine"]["state"] == "degraded"
    assert "google_live: missing_config" in components["ai_engine"]["warnings"]
    assert components["local_ai_server"]["state"] == "degraded"
    assert "stt: model missing" in components["local_ai_server"]["warnings"]
    assert components["directories"]["state"] == "error"
    assert components["platform"]["state"] == "ready"
    assert components["asterisk"]["state"] == "ready"
    assert components["sessions"]["state"] == "ready"


def test_local_ai_config_degraded_marks_component_degraded():
    results = _sample_results()
    local_config = results["health"]["local_ai_server"]["details"]["config"]
    local_config["degraded"] = True
    local_config["startup_errors"] = {}
    results["health"]["local_ai_server"]["details"]["models"] = {
        "stt": {"loaded": True},
        "llm": {"loaded": True},
        "tts": {"loaded": True},
    }

    components = live_status.normalize_probe_results(results)

    assert components["local_ai_server"]["state"] == "degraded"
    assert components["local_ai_server"]["details"]["degraded"] is True


def _minimal_mode_results(*, tts_loaded=True, runtime_mode="minimal"):
    results = _sample_results()
    results["health"]["ai_engine"]["details"].update(
        default_target="local_hybrid_ollama", local_full_agent_in_use=False,
    )
    results["health"]["ai_engine"]["details"]["pipelines"] = {
        "local_hybrid_ollama": {"stt": "local_stt", "llm": "native_llm", "tts": "local_tts", "uses_builtin_llm": False, "valid": True, "healthy": True, "failures": []},
    }
    local_details = results["health"]["local_ai_server"]["details"]
    local_details["config"] = {"runtime_mode": runtime_mode, "degraded": False, "startup_errors": {}}
    local_details["models"] = {"stt": {"loaded": True}, "llm": {"loaded": False}, "tts": {"loaded": tts_loaded}}
    results["config"] = {
        "default_provider": "local_hybrid_ollama",
        "active_pipeline": "local_hybrid_ollama",
        "providers": {
            "native_llm": {"type": "openai", "chat_model": "provider-model", "max_tokens": 64, "api_key": "dummy-key"},
        },
        "pipelines": {
            "local_hybrid_ollama": {
                "stt": "local_stt", "llm": "native_llm", "tts": "local_tts",
                "options": {"llm": {"model": "big-model", "max_tokens": 200, "temperature": 0.7}},
            },
        },
    }
    results["catalog"] = {"state": "ready", "pipelines": [], "agents": [], "providers": []}
    return results


def test_minimal_mode_unloaded_builtin_llm_is_not_degraded():
    components = live_status.normalize_probe_results(_minimal_mode_results())

    local = components["local_ai_server"]
    assert local["state"] == "ready"
    assert local["summary"] == "Local AI connected, 2/2 models loaded (built-in LLM off in minimal mode)"
    assert local["details"]["pipeline_llm"] == {
        "pipeline": "local_hybrid_ollama", "provider": "native_llm", "type": "openai", "local": False,
        "model": "big-model", "max_tokens": 200, "temperature": 0.7, "context": None,
        "builtin_llm_needed": False,
    }


def test_minimal_mode_still_warns_when_a_required_model_fails():
    components = live_status.normalize_probe_results(_minimal_mode_results(tts_loaded=False))
    assert components["local_ai_server"]["state"] == "degraded"
    assert components["local_ai_server"]["summary"].startswith("Local AI connected, 1/2 models loaded")

    results = _minimal_mode_results()
    results["health"]["local_ai_server"]["details"]["config"]["startup_errors"] = {"stt": "model missing"}
    assert live_status.normalize_probe_results(results)["local_ai_server"]["state"] == "degraded"

    # Outside minimal mode an unloaded built-in LLM is still a real gap.
    full = live_status.normalize_probe_results(_minimal_mode_results(runtime_mode="full"))
    assert full["local_ai_server"]["state"] == "degraded"
    assert full["local_ai_server"]["summary"] == "Local AI connected, 2/3 models loaded"


def test_pipeline_llm_reports_saved_limits_without_runtime_errors():
    results = _minimal_mode_results()
    del results["config"]["pipelines"]["local_hybrid_ollama"]["options"]
    results["health"]["ai_engine"]["details"]["pipelines"]["local_hybrid_ollama"].update(
        healthy=False, failures=[{"component": "llm", "key": "native_llm", "error": "Connection refused https://example.invalid/?token=private"}],
    )

    llm = live_status.normalize_probe_results(results)["local_ai_server"]["details"]["pipeline_llm"]

    assert (llm["model"], llm["max_tokens"]) == ("provider-model", 64)
    assert "check" not in llm and "error" not in llm
    assert "private" not in str(llm)
    assert "api_key" not in llm
    results["config"]["default_provider"] = "openai_realtime"
    results["config"]["active_pipeline"] = None
    assert live_status.normalize_probe_results(results)["local_ai_server"]["details"]["pipeline_llm"] is None


def _example_shaped_results(default):
    # Shaped like config/ai-agent.example.yaml: component keys resolve to providers by prefix.
    results = _minimal_mode_results()
    results["health"]["ai_engine"]["details"]["default_target"] = default
    results["health"]["ai_engine"]["details"]["pipelines"] = {
        "local_hybrid": {"stt": "local_stt", "llm": "openai_llm", "tts": "local_tts", "valid": True, "healthy": True, "failures": []},
        "local_only": {"stt": "local_stt", "llm": "local_llm", "tts": "local_tts", "valid": True, "healthy": True, "failures": []},
    }
    results["config"] = {
        "default_provider": default,
        "active_pipeline": default,
        "providers": {
            "local": {"enabled": True, "ws_url": "ws://127.0.0.1:8765"},
            "openai": {"enabled": True, "api_key": "${OPENAI_API_KEY}", "chat_model": "gpt-example", "max_tokens": 150},
            "openai_realtime": {"enabled": True, "type": "openai_realtime"},
        },
        "pipelines": {
            "local_hybrid": {"stt": "local_stt", "llm": "openai_llm", "tts": "local_tts"},
            "local_only": {"stt": "local_stt", "llm": "local_llm", "tts": "local_tts"},
        },
    }
    # This fixture describes one enabled route. Exercise additional enabled
    # consumers separately with catalog and saved config in agreement.
    for name, entry in results["config"]["pipelines"].items():
        entry["enabled"] = name == default
        running = results["health"]["ai_engine"]["details"]["pipelines"]
        if name != default:
            del running[name]
        else:
            running[name]["uses_builtin_llm"] = name == "local_only"
    return results


def test_pipeline_llm_resolves_component_keys_by_provider_prefix():
    hybrid = live_status.normalize_probe_results(_example_shaped_results("local_hybrid"))["local_ai_server"]
    llm = hybrid["details"]["pipeline_llm"]
    assert (llm["provider"], llm["local"], llm["model"], llm["max_tokens"]) == ("openai_llm", False, "gpt-example", 150)
    assert hybrid["state"] == "ready"

    local_only = live_status.normalize_probe_results(_example_shaped_results("local_only"))["local_ai_server"]
    assert local_only["details"]["pipeline_llm"]["local"] is True
    # The default pipeline needs the built-in LLM, so leaving it unloaded in minimal mode is a real failure.
    assert local_only["state"] == "degraded"
    assert local_only["summary"] == "Local AI connected, 2/3 models loaded"


def test_full_agent_default_reports_no_pipeline_llm_and_keeps_llm_required():
    local = live_status.normalize_probe_results(_example_shaped_results("openai_realtime"))["local_ai_server"]
    assert local["details"]["pipeline_llm"] is None
    assert local["state"] == "degraded"


def _catalog(pipelines=(), agents=(), providers=()):
    return {"state": "ready", "pipelines": list(pipelines), "agents": list(agents), "providers": list(providers)}


def test_builtin_llm_stays_required_when_another_enabled_pipeline_or_local_agent_needs_it():
    needs_llm = {"name": "local_only", "enabled": True, "local_components": ["stt", "llm", "tts"]}
    local_agent = {"name": "local", "kind": "local", "full_agent": True}
    for catalog in (
        _catalog([needs_llm]),
        _catalog(agents=[{"enabled": True, "route": {"kind": "provider", "provider_instance": "local"}}], providers=[local_agent]),
    ):
        results = _minimal_mode_results()
        results["catalog"] = catalog
        local = live_status.normalize_probe_results(results)["local_ai_server"]
        assert local["details"]["pipeline_llm"]["builtin_llm_needed"] is True
        assert local["state"] == "degraded"

    # Disabled pipelines and inactive agents do not count.
    for catalog in (
        _catalog([{**needs_llm, "enabled": False}]),
        _catalog(agents=[{"enabled": False, "route": {"kind": "provider", "provider_instance": "local"}}], providers=[local_agent]),
    ):
        results = _minimal_mode_results()
        results["catalog"] = catalog
        assert live_status.normalize_probe_results(results)["local_ai_server"]["state"] == "ready"

    # An unreadable catalog (e.g. a locked agents DB) keeps the built-in LLM required.
    for catalog in ({"state": "unavailable", "pipelines": [], "agents": [], "providers": []}, None):
        results = _minimal_mode_results()
        results["catalog"] = catalog
        local = live_status.normalize_probe_results(results)["local_ai_server"]
        assert local["details"]["pipeline_llm"]["builtin_llm_needed"] is True
        assert local["state"] == "degraded"


def test_unresolved_pipeline_llm_provider_keeps_builtin_llm_required():
    for providers in ([], {}, {"other_llm": {"type": "openai"}}):
        results = _minimal_mode_results()
        results["config"]["providers"] = providers
        local = live_status.normalize_probe_results(results)["local_ai_server"]
        assert local["details"]["pipeline_llm"] is None
        assert local["state"] == "degraded"
    # A valid external provider still drops the requirement.
    assert live_status.normalize_probe_results(_minimal_mode_results())["local_ai_server"]["state"] == "ready"


def _llm_for(provider_key, provider, options=None):
    results = _minimal_mode_results()
    pipeline = results["config"]["pipelines"]["local_hybrid_ollama"]
    pipeline["llm"] = provider_key
    pipeline["options"] = {"llm": options or {}}
    results["config"]["providers"] = {provider_key: provider}
    return live_status.normalize_probe_results(results)["local_ai_server"]


def test_untyped_local_llm_block_is_the_builtin_llm_and_types_are_normalized():
    local = _llm_for("local_llm", {"enabled": True, "ws_url": "ws://127.0.0.1:8765"})
    assert local["details"]["pipeline_llm"]["local"] is True
    assert local["state"] == "degraded"
    retyped = _llm_for("local_llm", {"type": " OpenAI ", "chat_model": "remote-model"})["details"]["pipeline_llm"]
    assert (retyped["type"], retyped["local"], retyped["model"]) == ("openai", False, "remote-model")


def test_pipeline_llm_limits_follow_the_selected_adapter():
    ollama = _llm_for(
        "ollama_llm", {"type": "ollama", "model": "llama-big", "max_tokens": 120, "num_ctx": 8192},
        {"chat_model": "ignored", "max_completion_tokens": 999},
    )["details"]["pipeline_llm"]
    assert (ollama["model"], ollama["max_tokens"], ollama["context"]) == ("llama-big", 120, 8192)
    assert _llm_for("ollama_llm", {"type": "ollama"})["details"]["pipeline_llm"]["max_tokens"] == 200
    # The adapter reads num_ctx before context_window on the merged provider + options dict.
    assert _llm_for("ollama_llm", {"type": "ollama", "num_ctx": 8192}, {"context_window": 2048})["details"]["pipeline_llm"]["context"] == 8192
    assert _llm_for("ollama_llm", {"type": "ollama", "num_ctx": 8192}, {"num_ctx": 4096})["details"]["pipeline_llm"]["context"] == 4096
    google = _llm_for("google_llm", {"type": "google", "llm_model": "gemini-x"}, {"max_output_tokens": 300})["details"]["pipeline_llm"]
    assert (google["model"], google["max_tokens"], google["context"]) == ("gemini-x", 300, None)
    minimax = _llm_for("minimax_llm", {"type": "minimax", "chat_model": "m3", "max_tokens": 90}, {"num_ctx": 4096})["details"]["pipeline_llm"]
    assert (minimax["model"], minimax["max_tokens"], minimax["context"]) == ("m3", 90, None)
    openai = _llm_for("openai_llm", {"type": "openai", "chat_model": "p", "max_completion_tokens": 50}, {"model": "o", "max_tokens": 70})["details"]["pipeline_llm"]
    assert (openai["model"], openai["max_tokens"]) == ("o", 70)


def test_platform_failed_checks_are_error_not_unreachable():
    results = _sample_results()
    results["platform"] = {
        "summary": {
            "ready": False,
            "passed": 4,
            "total_checks": 5,
            "warnings": 0,
            "errors": 1,
        },
        "checks": [
            {
                "id": "architecture",
                "status": "error",
                "message": "Unsupported architecture",
                "blocking": True,
            }
        ],
    }

    components = live_status.normalize_probe_results(results)

    assert components["platform"]["state"] == "error"
    assert components["platform"]["errors"] == ["Unsupported architecture"]


def test_ai_engine_probe_preserves_degraded_health_without_provider_warnings():
    results = _sample_results()
    ai_details = results["health"]["ai_engine"]["details"]
    ai_details["status"] = "degraded"
    ai_details["ari_connected"] = False
    ai_details["providers"] = {"openai_realtime": {"ready": True}}

    components = live_status.normalize_probe_results(results)

    assert components["ai_engine"]["state"] == "degraded"
    assert components["ai_engine"]["summary"] == "AI Engine degraded"
    assert "health status: degraded" in components["ai_engine"]["warnings"]
    assert "ARI disconnected" in components["ai_engine"]["warnings"]


@pytest.mark.asyncio
async def test_status_hub_marks_stale_then_unreachable():
    now = {"mono": 100.0, "wall": "2026-06-26T00:00:00Z"}
    hub = StatusHub(
        stale_after_seconds=5.0,
        unreachable_after_seconds=10.0,
        monotonic_clock=lambda: now["mono"],
        wall_clock=lambda: now["wall"],
    )

    first = await hub.upsert_components({"ai_engine": component(state="ready", summary="ok")})
    assert first["ai_engine"]["freshness"] == "fresh"
    assert first["ai_engine"]["state"] == "ready"

    now["mono"] += 6.0
    stale = await hub.snapshot()
    assert stale["ai_engine"]["freshness"] == "stale"
    assert stale["ai_engine"]["state"] == "ready"
    assert stale["summary"]["state"] == "ready"

    now["mono"] += 5.0
    expired = await hub.snapshot()
    assert expired["ai_engine"]["freshness"] == "expired"
    assert expired["ai_engine"]["state"] == "unreachable"
    assert expired["summary"]["state"] == "error"


@pytest.mark.asyncio
async def test_status_hub_subscriber_queue_keeps_latest_event():
    hub = StatusHub(queue_size=1)
    queue = await hub.subscribe()
    await queue.get()

    await hub.upsert_components({"ai_engine": component(state="ready", summary="one")})
    await hub.upsert_components({"ai_engine": component(state="degraded", summary="two")})

    event = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert event["data"]["event_id"] == 2
    assert event["data"]["ai_engine"]["summary"] == "two"
    await hub.unsubscribe(queue)


@pytest.mark.asyncio
async def test_status_hub_prefers_fresh_push_over_probe_then_allows_stale_probe():
    now = {"mono": 100.0, "wall": "2026-06-26T00:00:00Z"}
    hub = StatusHub(
        stale_after_seconds=5.0,
        unreachable_after_seconds=20.0,
        monotonic_clock=lambda: now["mono"],
        wall_clock=lambda: now["wall"],
    )

    await hub.upsert_components({
        "ai_engine": component(state="ready", summary="pushed", source="push")
    })
    fresh_probe = await hub.upsert_components({
        "ai_engine": component(state="error", summary="probe miss", source="probe")
    })
    assert fresh_probe["components"]["ai_engine"]["summary"] == "pushed"
    assert fresh_probe["components"]["ai_engine"]["source"] == "push"

    now["mono"] += 6.0
    stale_probe = await hub.upsert_components({
        "ai_engine": component(state="ready", summary="probe recovered", source="probe")
    })
    assert stale_probe["components"]["ai_engine"]["summary"] == "probe recovered"
    assert stale_probe["components"]["ai_engine"]["source"] == "probe"


@pytest.mark.asyncio
async def test_refresh_live_status_uses_existing_probe_handlers(monkeypatch):
    async def fake_probe():
        await live_status.status_hub.upsert_components(live_status.normalize_probe_results(_sample_results()))
        return _sample_results()

    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "probe_live_status", fake_probe)

    snapshot = await live_status.refresh_live_status()

    assert snapshot["version"] == 1
    assert snapshot["components"]["platform"]["state"] == "ready"
    assert snapshot["components"]["local_ai_server"]["state"] == "degraded"
    assert snapshot["summary"]["state"] == "error"


@pytest.mark.asyncio
async def test_refresh_live_status_keeps_probe_collection_on_current_loop(monkeypatch):
    running_loop = asyncio.get_running_loop()
    observed = {"same_loop": False}

    async def fake_probe():
        observed["same_loop"] = asyncio.get_running_loop() is running_loop
        await live_status.status_hub.upsert_components(live_status.normalize_probe_results(_sample_results()))
        return _sample_results()

    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "probe_live_status", fake_probe)

    await live_status.refresh_live_status()

    assert observed["same_loop"] is True


def test_default_poll_interval_refreshes_before_probe_components_expire(monkeypatch):
    monkeypatch.delenv("LIVE_STATUS_POLL_INTERVAL_SECONDS", raising=False)

    assert live_status._poll_interval_seconds() < live_status.status_hub.unreachable_after_seconds


def test_live_status_endpoint_returns_snapshot(monkeypatch):
    async def fake_probe():
        await live_status.status_hub.upsert_components(live_status.normalize_probe_results(_sample_results()))
        return _sample_results()

    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "probe_live_status", fake_probe)
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)

    app = FastAPI()
    authorize_admin(app)
    app.include_router(live_status.router, prefix="/api/system")
    response = TestClient(app).get("/api/system/live-status")

    assert response.status_code == 200
    body = response.json()
    assert body["components"]["ai_engine"]["details"]["ari_connected"] is True
    assert body["components"]["directories"]["errors"] == [
        "media_dir_configured: AST_MEDIA_DIR not set in environment"
    ]


def test_live_status_endpoint_returns_fully_hydrated_snapshot_without_probe(monkeypatch):
    async def forbidden_probe():
        raise AssertionError("probe should not run when the hub already has probe-owned data")

    hub = StatusHub()
    asyncio.run(hub.upsert_components({
        "ai_engine": component(state="ready", summary="AI Engine pushed", source="push"),
        "sessions": component(state="ready", summary="No active calls", source="probe"),
        "directories": component(state="ready", summary="directories ok", source="probe"),
        "platform": component(state="ready", summary="platform ok", source="probe"),
        "asterisk": component(state="ready", summary="asterisk ok", source="probe"),
        "metrics": component(state="ready", summary="metrics ok", source="probe"),
    }))
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "probe_live_status", forbidden_probe)
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)

    app = FastAPI()
    authorize_admin(app)
    app.include_router(live_status.router, prefix="/api/system")
    response = TestClient(app).get("/api/system/live-status")

    assert response.status_code == 200
    body = response.json()
    assert body["components"]["ai_engine"]["summary"] == "AI Engine pushed"
    assert body["components"]["ai_engine"]["source"] == "push"


def test_live_status_endpoint_enriches_incomplete_push_snapshot(monkeypatch):
    async def fake_probe():
        await live_status.status_hub.upsert_components(live_status.normalize_probe_results(_sample_results()))
        return _sample_results()

    hub = StatusHub()
    asyncio.run(hub.upsert_components({
        "ai_engine": component(state="ready", summary="AI Engine pushed", source="push")
    }))
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "probe_live_status", fake_probe)
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)

    app = FastAPI()
    authorize_admin(app)
    app.include_router(live_status.router, prefix="/api/system")
    response = TestClient(app).get("/api/system/live-status")

    assert response.status_code == 200
    body = response.json()
    assert body["components"]["ai_engine"]["summary"] == "AI Engine pushed"
    assert body["components"]["directories"]["state"] == "error"
    assert body["components"]["metrics"]["metrics"]["cpu"]["percent"] == 1.0


def test_live_status_publish_requires_service_token(monkeypatch):
    monkeypatch.delenv("LIVE_STATUS_PUSH_TOKEN", raising=False)
    monkeypatch.delenv("HEALTH_API_TOKEN", raising=False)
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)

    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post("/api/system/live-status/publish", json={"components": {}})

    assert response.status_code == 503


def test_live_status_publish_upserts_pushed_components(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "push-secret")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)
    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)

    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post(
        "/api/system/live-status/publish",
        headers={"Authorization": "Bearer push-secret"},
        json={
            "source": "ai_engine",
            "components": {
                "ai_engine": {
                    "state": "ready",
                    "summary": "AI Engine pushed status",
                    "details": {"ari_connected": True},
                },
                "sessions": {
                    "state": "ready",
                    "summary": "0 active calls",
                    "details": {"active_calls": 0, "sessions": []},
                },
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    snapshot = asyncio.run(hub.snapshot())
    assert snapshot["components"]["ai_engine"]["source"] == "push"
    assert snapshot["components"]["ai_engine"]["publisher"] == "ai_engine"
    assert snapshot["components"]["sessions"]["details"]["active_calls"] == 0


def test_live_status_publish_adds_pipeline_llm_to_local_ai_push(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "push-secret")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)
    results = _minimal_mode_results()
    monkeypatch.setattr(live_status, "_read_pipeline_config", lambda: results["config"])
    monkeypatch.setattr(live_status, "_read_topology_catalog", lambda: results.get("catalog"))
    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    asyncio.run(hub.upsert_components({"ai_engine": component(
        state="ready", summary="AI Engine ready", details=results["health"]["ai_engine"]["details"],
    )}))

    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post(
        "/api/system/live-status/publish",
        headers={"Authorization": "Bearer push-secret"},
        json={"source": "local_ai_server", "components": {"local_ai_server": {
            "state": "ready", "summary": "Local AI ready, 2/2 models loaded",
            "details": results["health"]["local_ai_server"]["details"],
        }}},
    )

    assert response.status_code == 200
    llm = asyncio.run(hub.snapshot())["components"]["local_ai_server"]["details"]["pipeline_llm"]
    assert (llm["provider"], llm["model"], llm["max_tokens"]) == ("native_llm", "big-model", 200)


def _push_local(monkeypatch, results, *, details=None):
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "push-secret")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)
    monkeypatch.setattr(live_status, "_read_pipeline_config", lambda: results["config"])
    monkeypatch.setattr(live_status, "_read_topology_catalog", lambda: results.get("catalog"))
    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    asyncio.run(hub.upsert_components({"ai_engine": component(
        state="ready", summary="AI Engine ready", details=results["health"]["ai_engine"]["details"],
    )}))
    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post(
        "/api/system/live-status/publish",
        headers={"Authorization": "Bearer push-secret"},
        # Local AI pushes its status response as details, with runtime_mode under config.
        json={"source": "local_ai_server", "components": {"local_ai_server": {
            "state": "ready", "summary": "Local AI ready, 2/2 models loaded",
            "details": details or results["health"]["local_ai_server"]["details"],
        }}},
    )
    assert response.status_code == 200
    return asyncio.run(hub.snapshot())["components"]["local_ai_server"]


def test_live_status_publish_degrades_local_llm_pipeline_like_the_probe(monkeypatch):
    pushed = _push_local(monkeypatch, _example_shaped_results("local_only"))
    assert pushed["details"]["pipeline_llm"]["local"] is True
    assert pushed["state"] == "degraded"
    assert pushed["summary"] == "Local AI degraded, built-in LLM not loaded in minimal mode"

    assert _push_local(monkeypatch, _example_shaped_results("local_hybrid"))["state"] == "ready"


def test_live_status_publish_keeps_llm_required_when_another_pipeline_needs_it(monkeypatch):
    results = _minimal_mode_results()
    results["catalog"] = _catalog([{"name": "local_only", "enabled": True, "local_components": ["llm"]}])
    pushed = _push_local(monkeypatch, results)
    assert pushed["details"]["pipeline_llm"]["builtin_llm_needed"] is True
    assert pushed["state"] == "degraded"


def test_live_status_publish_survives_pipeline_llm_failure(monkeypatch):
    def broken(*_args):
        raise RuntimeError("bad config")

    monkeypatch.setattr(live_status, "_default_pipeline_llm", broken)
    pushed = _push_local(monkeypatch, _minimal_mode_results())
    assert pushed["details"]["pipeline_llm"] is None
    assert pushed["state"] == "degraded"


def test_live_status_publish_rejects_unsupported_component(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "push-secret")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)

    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post(
        "/api/system/live-status/publish",
        headers={"Authorization": "Bearer push-secret"},
        json={
            "components": {
                "platform": {"state": "ready", "summary": "not service owned"},
            },
        },
    )

    assert response.status_code == 400


def test_live_status_publish_token_prefers_dotenv_over_stale_process_env(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "old-process-secret")
    monkeypatch.setattr(
        live_status.system_api,
        "_dotenv_value",
        lambda key: "new-dotenv-secret" if key == "LIVE_STATUS_PUSH_TOKEN" else None,
    )

    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post(
        "/api/system/live-status/publish",
        headers={"Authorization": "Bearer new-dotenv-secret"},
        json={"components": {"ai_engine": {"state": "ready", "summary": "ok"}}},
    )

    assert response.status_code == 200


def test_poll_interval_prefers_dotenv_over_process_env(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_POLL_INTERVAL_SECONDS", "10")
    monkeypatch.setattr(
        live_status.system_api,
        "_dotenv_value",
        lambda key: "45" if key == "LIVE_STATUS_POLL_INTERVAL_SECONDS" else None,
    )

    assert live_status._poll_interval_seconds() == 45.0


def test_poll_interval_falls_back_to_process_env_when_dotenv_absent(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_POLL_INTERVAL_SECONDS", "60")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)

    assert live_status._poll_interval_seconds() == 60.0


def test_poll_interval_uses_default_when_both_absent(monkeypatch):
    monkeypatch.delenv("LIVE_STATUS_POLL_INTERVAL_SECONDS", raising=False)
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)

    assert live_status._poll_interval_seconds() == 10.0


def test_initial_probe_timeout_prefers_dotenv_over_process_env(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS", "1")
    monkeypatch.setattr(
        live_status.system_api,
        "_dotenv_value",
        lambda key: "5" if key == "LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS" else None,
    )

    assert live_status._initial_probe_timeout_seconds() == 5.0


def test_initial_probe_timeout_falls_back_to_process_env_when_dotenv_absent(monkeypatch):
    monkeypatch.setenv("LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS", "3")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)

    assert live_status._initial_probe_timeout_seconds() == 3.0


def test_initial_probe_timeout_uses_default_when_both_absent(monkeypatch):
    monkeypatch.delenv("LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)

    assert live_status._initial_probe_timeout_seconds() == 2.0


def test_encode_sse_formats_snapshot_event():
    encoded = live_status.encode_sse("snapshot", {"hello": "world"}, 42)

    assert encoded.startswith("id: 42\nevent: snapshot\n")
    assert encoded.endswith("\n\n")
    payload = encoded.split("data: ", 1)[1].strip()
    assert json.loads(payload) == {"hello": "world"}


def test_push_credential_uses_digest_comparison(monkeypatch):
    import hmac
    from unittest.mock import patch
    import pytest
    from fastapi import HTTPException

    monkeypatch.setattr(live_status, "_push_token", lambda: "fixture-token")
    with patch.object(hmac, "compare_digest", wraps=hmac.compare_digest) as compared:
        live_status._require_push_auth("Bearer fixture-token")
        for header in (None, "Bearer fixture-token-x", "Bearer ü"):
            with pytest.raises(HTTPException) as denied:
                live_status._require_push_auth(header)
            assert denied.value.status_code == 403
        assert compared.call_count == 4
    monkeypatch.setattr(live_status, "_push_token", lambda: "")
    with pytest.raises(HTTPException) as unavailable:
        live_status._require_push_auth(None)
    assert unavailable.value.status_code == 503


@pytest.mark.asyncio
async def test_cold_readers_share_refresh_without_cancelling_its_workers(monkeypatch):
    monkeypatch.setattr(live_status, "status_hub", StatusHub())
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)
    monkeypatch.setattr(live_status, "_initial_probe_timeout_seconds", lambda: .01)
    release = asyncio.Event()
    calls = 0
    cancelled = 0
    async def probe():
        nonlocal calls, cancelled
        calls += 1
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled += 1
            raise
        await live_status.status_hub.upsert_components(live_status.normalize_probe_results(_sample_results()))
        return _sample_results()
    monkeypatch.setattr(live_status, "probe_live_status", probe)
    try:
        await asyncio.gather(*(live_status.get_live_status() for _ in range(8)))
        assert calls == 1
        assert cancelled == 0
        release.set()
        result = await live_status.refresh_live_status()
        assert result["components"]["sessions"]["state"] == "ready"
        assert calls == 1
    finally:
        release.set()
        await live_status.stop_probe_loop()


@pytest.mark.asyncio
async def test_fast_sessions_publish_while_optional_health_probe_is_pending(monkeypatch):
    monkeypatch.setattr(live_status, "status_hub", StatusHub())
    release = asyncio.Event()
    async def slow():
        await release.wait()
        await live_status.status_hub.upsert_components(live_status.normalize_probe_results(_sample_results()))
        return _sample_results()["health"]
    async def sessions():
        return {"active_calls": 3, "reachable": True, "sessions": []}
    async def quick():
        return {}
    monkeypatch.setattr(live_status.system_api, "get_system_health", slow)
    monkeypatch.setattr(live_status.system_api, "get_active_sessions", sessions)
    for name in ("get_directory_health", "get_platform", "asterisk_status", "get_system_metrics"):
        monkeypatch.setattr(live_status.system_api, name, quick)
    task = asyncio.create_task(live_status.refresh_live_status())
    try:
        async def observed():
            while "sessions" not in (await live_status.status_hub.snapshot())["components"]:
                await asyncio.sleep(0)
        await asyncio.wait_for(observed(), .1)
        snapshot = await live_status.status_hub.snapshot()
        assert snapshot["components"]["sessions"]["details"]["active_calls"] == 3
        assert not task.done()
    finally:
        release.set()
        await task
        await live_status.stop_probe_loop()


@pytest.mark.asyncio
async def test_stale_sessions_refresh_on_demand_without_waiting_for_optional_probe(monkeypatch):
    clock = [0.0]
    hub = StatusHub(monotonic_clock=lambda: clock[0])
    await hub.upsert_components({"sessions": component(state="ready", summary="old", details={"active_calls":1})})
    clock[0] = 20.0  # Older than the 15s fresh window, within the 30s poll interval.
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)
    monkeypatch.setattr(live_status, "_initial_probe_timeout_seconds", lambda: .1)
    release = asyncio.Event()
    reads = []
    async def slow():
        await release.wait()
        return {}
    async def sessions():
        reads.append(True)
        return {"active_calls":2,"reachable":True,"sessions":[]}
    async def quick(): return {}
    monkeypatch.setattr(live_status.system_api, "get_system_health", slow)
    monkeypatch.setattr(live_status.system_api, "get_active_sessions", sessions)
    for name in ("get_directory_health", "get_platform", "asterisk_status", "get_system_metrics"):
        monkeypatch.setattr(live_status.system_api, name, quick)
    try:
        results = await asyncio.gather(*(live_status.get_live_status() for _ in range(4)))
        assert len(reads) == 1
        assert all(result["components"]["sessions"]["freshness"] == "fresh" for result in results)
        assert all(result["components"]["sessions"]["details"]["active_calls"] == 2 for result in results)
        assert not live_status._task_state().components["health"].done()
    finally:
        release.set()
        await live_status.stop_probe_loop()


def test_default_poll_and_collection_budget_fit_within_session_freshness(monkeypatch):
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda _: None)
    monkeypatch.delenv("LIVE_STATUS_POLL_INTERVAL_SECONDS", raising=False)
    monkeypatch.delenv("LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS", raising=False)
    assert (live_status._poll_interval_seconds() + live_status._initial_probe_timeout_seconds()
            <= live_status.status_hub.stale_after_seconds)


@pytest.mark.asyncio
async def test_malformed_health_observation_publishes_error_without_losing_other_probes(monkeypatch):
    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "_initial_probe_timeout_seconds", lambda: .1)
    async def malformed():
        return {"ai_engine": {"details": {"providers": ["not-a-provider-map"]}}}
    async def sessions():
        return {"active_calls": 2, "reachable": True, "sessions": []}
    async def quick():
        return {}
    monkeypatch.setattr(live_status.system_api, "get_system_health", malformed)
    monkeypatch.setattr(live_status.system_api, "get_active_sessions", sessions)
    for name in ("get_directory_health", "get_platform", "asterisk_status", "get_system_metrics"):
        monkeypatch.setattr(live_status.system_api, name, quick)
    try:
        # A refresh may return a partial snapshot while the health probe reads
        # configuration in a worker thread. Test the published observation,
        # independent of whether it finished inside the first refresh budget.
        await live_status.refresh_live_status()
        pending = tuple(live_status._task_state().components.values())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=5)
        snapshot = await hub.snapshot()
        assert snapshot["components"]["ai_engine"]["state"] == "error"
        assert snapshot["components"]["local_ai_server"]["state"] == "error"
        assert snapshot["components"]["sessions"]["state"] == "ready"
        assert snapshot["components"]["sessions"]["details"]["active_calls"] == 2
        assert all(task.exception() is None for task in live_status._task_state().components.values() if task.done())
    finally:
        await live_status.stop_probe_loop()


def test_probe_lifecycle_is_owned_and_stopped_by_its_event_loop(monkeypatch):
    """Independent app lifespans cannot reuse/cancel another loop's producers."""
    # Probes deliberately stay pending: this verifies producer task ownership,
    # not concurrent cross-loop use of the process-global StatusHub/queues.
    async def pending():
        await asyncio.Event().wait()
    for name in ('get_system_health','get_active_sessions','get_directory_health',
                 'get_platform','asterisk_status','get_system_metrics'):
        monkeypatch.setattr(live_status.system_api, name, pending)
    loops = [asyncio.new_event_loop(), asyncio.new_event_loop()]
    owned = []
    async def start():
        live_status._ensure_probe_loop()
        for _ in range(5):
            await asyncio.sleep(0)
        return {task for task in asyncio.all_tasks() if task is not asyncio.current_task()}
    try:
        for loop in loops:
            tasks = loop.run_until_complete(start())
            owned.append(tasks)
            assert any(task.get_name() == 'live-status-probe-loop' for task in tasks)
            assert any(task.get_name() == 'live-status-sessions' for task in tasks)
        loops[1].run_until_complete(live_status.stop_probe_loop())
        assert all(task.done() for task in owned[1])
        assert loops[1] not in live_status._loop_tasks
        assert all(task.cancelling() == 0 for task in owned[0])
        loops[0].run_until_complete(asyncio.sleep(0))
        assert all(not task.done() for task in owned[0])
        loops[0].run_until_complete(live_status.stop_probe_loop())
        assert all(task.done() for task in owned[0])
        assert loops[0] not in live_status._loop_tasks
    finally:
        # Each loop cleans only its own tasks, even on a pre-fix assertion error.
        for loop in loops:
            tasks = asyncio.all_tasks(loop)
            for task in tasks:
                task.cancel()
            async def drain(tasks=tasks):
                await asyncio.gather(*tasks, return_exceptions=True)
            loop.run_until_complete(drain())
            loop.close()


@pytest.mark.parametrize("age,state,expected", [
    (0, "ready", "ok"), (0, "degraded", "ok"),
    (6, "ready", "unknown"), (11, "ready", "unknown"),
    (0, "unreachable", "unknown"), (0, "unknown", "unknown"),
])
def test_local_push_preserves_engine_check_freshness(monkeypatch, age, state, expected):
    original_snapshot = StatusHub.snapshot
    async def snapshot(hub):
        result = await original_snapshot(hub)
        engine = result["components"].get("ai_engine")
        if engine:
            engine["state"] = state
            engine["freshness"] = "expired" if age > 10 else "stale" if age else "fresh"
        return result
    monkeypatch.setattr(StatusHub, "snapshot", snapshot)
    local = _push_local(monkeypatch, _minimal_mode_results())
    assert local["freshness"] == "fresh"
    assert "check" not in local["details"]["pipeline_llm"]
    assert "error" not in local["details"]["pipeline_llm"]


@pytest.mark.parametrize("age,freshness", [(6, "stale"), (11, "expired")])
def test_engine_push_preserves_local_freshness(monkeypatch, age, freshness):
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "push-secret")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)
    now = [100.0]
    hub = StatusHub(stale_after_seconds=5, unreachable_after_seconds=10, monotonic_clock=lambda: now[0])
    monkeypatch.setattr(live_status, "status_hub", hub)
    asyncio.run(hub.upsert_components({"local_ai_server": component(state="ready", summary="Local AI ready")}))
    now[0] += age
    before = asyncio.run(hub.snapshot())["components"]["local_ai_server"]
    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post("/api/system/live-status/publish", headers={"Authorization": "Bearer push-secret"},
        json={"source": "ai_engine", "components": {"ai_engine": {"state": "ready", "summary": "Engine ready"}}})
    assert response.status_code == 200
    local = asyncio.run(hub.snapshot())["components"]["local_ai_server"]
    assert local == before
    assert local["freshness"] == freshness


def test_unknown_catalog_usage_keeps_builtin_required():
    for catalog in (
        _catalog(agents=[{"enabled": True, "route": {"kind": "unresolved"}}]),
        _catalog(pipelines=[{"enabled": True, "local_components": [], "component_kinds": {"stt": "local", "llm": None, "tts": "local"}}]),
        _catalog(pipelines=[{"enabled": True}]),
    ):
        assert live_status._builtin_llm_needed(catalog) is True
    assert live_status._builtin_llm_needed(_catalog()) is False


@pytest.mark.parametrize("entry", ["openai", {"provider": "openai"}, {"llm": "openai_llm"}])
def test_saved_pipeline_shorthand_and_inherited_openai_limits(entry):
    config = {"default_provider": "p", "pipelines": {"p": entry}, "providers": {
        "openai": {"chat_model": "inherited", "max_tokens": 87}, "openai_llm": {"enabled": True},
    }}
    llm = live_status._default_pipeline_llm(config, _catalog())
    assert (llm["model"], llm["max_tokens"]) == ("inherited", 87)
    config["providers"]["openai_llm"].update(chat_model="override", max_tokens=99)
    assert live_status._default_pipeline_llm(config, _catalog())["max_tokens"] == 99


@pytest.mark.parametrize("problem", [None, "warning", "error", "startup", "config", "tts", "summary", "metrics"])
def test_old_producer_degradation_is_normalized_only_when_optional_llm_is_the_sole_gap(monkeypatch, problem):
    results = _minimal_mode_results()
    monkeypatch.setenv("LIVE_STATUS_PUSH_TOKEN", "push-secret")
    monkeypatch.setattr(live_status.system_api, "_dotenv_value", lambda key: None)
    monkeypatch.setattr(live_status, "_read_pipeline_config", lambda: results["config"])
    monkeypatch.setattr(live_status, "_read_topology_catalog", lambda: results["catalog"])
    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    asyncio.run(hub.upsert_components({"ai_engine": component(
        state="ready", summary="Engine ready", details=results["health"]["ai_engine"]["details"],
    )}))
    raw = {"state": "degraded", "summary": "Local AI degraded, 2/3 models loaded",
        "details": results["health"]["local_ai_server"]["details"],
        "metrics": {"models_loaded": 2, "models_total": 3, "runtime_mode": "minimal"}}
    if problem == "warning": raw["warnings"] = ["other issue"]
    if problem == "error": raw["errors"] = ["other issue"]
    if problem == "startup": raw["details"]["config"]["startup_errors"] = {"tts": "failed"}
    if problem == "config": raw["details"]["config"]["degraded"] = True
    if problem == "tts": raw["details"]["models"]["tts"]["loaded"] = False
    if problem == "summary": raw["summary"] = "Other degradation"
    if problem == "metrics": raw["metrics"]["models_loaded"] = 1
    app = FastAPI()
    app.include_router(live_status.publish_router, prefix="/api/system")
    response = TestClient(app).post("/api/system/live-status/publish", headers={"Authorization": "Bearer push-secret"},
        json={"source": "local_ai_server", "components": {"local_ai_server": raw}})
    assert response.status_code == 200
    local = asyncio.run(hub.snapshot())["components"]["local_ai_server"]
    assert local["state"] == ("degraded" if problem else "ready")
    if not problem:
        assert local["metrics"]["models_total"] == 2

@pytest.mark.parametrize("other", ["local", None, {"provider": "local"}, {"llm": "local_llm"}])
def test_missing_nondefault_catalog_entry_preserves_builtin_requirement(monkeypatch, other):
    results = _minimal_mode_results()
    results["config"]["pipelines"]["secondary"] = other
    for local in (live_status.normalize_probe_results(results)["local_ai_server"], _push_local(monkeypatch, results)):
        assert local["state"] == "degraded"
        assert local["details"]["pipeline_llm"]["builtin_llm_needed"] is True


def test_unassigned_call_uses_active_pipeline_then_definition_order():
    config = _example_shaped_results("local_hybrid")["config"]
    config["pipelines"]["another"] = {"llm": "other_llm"}
    config["providers"]["other_llm"] = {"type": "ollama", "model": "other"}
    config["active_pipeline"] = "another"
    assert live_status._default_pipeline_llm(config)["model"] == "other"
    config.pop("active_pipeline")
    config["default_provider"] = "another"
    assert live_status._default_pipeline_llm(config)["pipeline"] == "local_hybrid"


def test_unapplied_route_edit_does_not_clear_live_llm_requirement():
    results = _minimal_mode_results()
    local = live_status.normalize_probe_results(results)["local_ai_server"]
    now = [0.0]
    hub = StatusHub(stale_after_seconds=5, monotonic_clock=lambda: now[0])
    engine = results["health"]["ai_engine"]["details"]
    routes = engine["pipelines"]
    routes["another"] = {"llm": "alias", "uses_builtin_llm": True}

    def refresh():
        return asyncio.run(hub.upsert_components({"ai_engine": component(
            state="ready", summary="Engine ready", details=engine,
        )}))["components"]["local_ai_server"]

    assert asyncio.run(hub.upsert_components({"local_ai_server": local}))["components"]["local_ai_server"]["state"] == "degraded"
    assert refresh()["details"]["pipeline_llm"]["builtin_llm_needed"] is True
    routes["another"] = {"llm": "alias"}  # Older engine, no evidence.
    assert refresh()["state"] == "degraded"
    routes["another"]["uses_builtin_llm"] = False
    assert refresh()["state"] == "ready"
    now[0] += 6
    stale = asyncio.run(hub.upsert_components({"local_ai_server": local}))["components"]["local_ai_server"]
    assert stale["state"] == "degraded"
    assert stale["freshness"] == "fresh"
    now[0] += 1
    assert refresh()["age_seconds"] == 1
    assert refresh()["state"] == "ready"


@pytest.mark.parametrize("change", [
    {"default_target": "local"}, {"default_target": None},
    {"local_full_agent_in_use": True}, {"local_full_agent_in_use": None},
])
def test_running_default_or_dialplan_override_keeps_llm_required(change):
    results = _minimal_mode_results()
    results["health"]["ai_engine"]["details"].update(change)
    hub = StatusHub()
    snapshot = asyncio.run(hub.upsert_components(live_status.normalize_probe_results(results)))
    local = snapshot["components"]["local_ai_server"]
    assert local["state"] == "degraded"
    assert local["details"]["pipeline_llm"]["builtin_llm_needed"] is True


def test_shared_push_cannot_grant_or_extend_an_llm_exemption():
    now = [0.0]
    hub = StatusHub(stale_after_seconds=5, monotonic_clock=lambda: now[0])
    data = live_status.normalize_probe_results(_minimal_mode_results())
    direct = data["ai_engine"]
    pushed = {**direct, "source": "push"}

    def state(engine):
        snapshot = asyncio.run(hub.upsert_components({"ai_engine": engine, "local_ai_server": data["local_ai_server"]}))
        return snapshot["components"]["local_ai_server"]["state"]

    assert state(pushed) == "degraded"
    assert state(direct) == "ready"
    assert state({**pushed, "details": {**pushed["details"], "local_full_agent_in_use": True}}) == "degraded"
    assert state(pushed) == "degraded"
    assert state(direct) == "ready"
    now[0] += 6
    assert state(pushed) == "degraded"


@pytest.mark.parametrize("kind", ["google", "telnyx", "telenyx", "minimax"])
def test_saved_provider_catalog_model_defaults_and_overrides(kind):
    from src.utils.provider_catalog import provider_default
    field = "llm_model" if kind == "google" else "chat_model"
    expected = provider_default("telnyx" if kind == "telenyx" else kind, field)
    config = {"type": kind}

    def saved(options=None):
        return _llm_for(kind + "_llm", config, options or {})["details"]["pipeline_llm"]["model"]

    assert saved() == expected
    config[field] = "explicit"
    assert saved() == "explicit"
    assert saved({"model": "override"}) == "override"


@pytest.mark.asyncio
async def test_slow_health_batch_does_not_renew_direct_llm_evidence(monkeypatch):
    now = [0.0]
    hub = StatusHub(stale_after_seconds=5, monotonic_clock=lambda: now[0])
    monkeypatch.setattr(live_status, "status_hub", hub)
    results = _minimal_mode_results()

    async def delayed():
        now[0] += 6
        return results["health"]

    async def other():
        return {}

    monkeypatch.setattr(live_status.system_api, "get_system_health", delayed)
    for method in ("get_active_sessions", "get_directory_health", "get_platform", "asterisk_status", "get_system_metrics"):
        monkeypatch.setattr(live_status.system_api, method, other)
    monkeypatch.setattr(live_status, "_read_pipeline_config", lambda: results["config"])
    monkeypatch.setattr(live_status, "_read_topology_catalog", lambda: results["catalog"])
    await live_status.probe_live_status()
    local = (await hub.snapshot())["components"]["local_ai_server"]
    assert local["freshness"] == "fresh"
    assert local["state"] == "degraded"
    assert local["details"]["pipeline_llm"]["builtin_llm_needed"] is True


@pytest.mark.parametrize("component_key", ["telnyx_llm", "telenyx_llm"])
@pytest.mark.parametrize("provider_key", ["telnyx_llm", "telenyx_llm", "telnyx", "telenyx"])
def test_telnyx_hydrated_alias_order_and_overrides(component_key, provider_key):
    config = _minimal_mode_results()["config"]
    pipeline = config["pipelines"]["local_hybrid_ollama"]
    pipeline.update(llm=component_key, options={})
    config["providers"] = {provider_key: {"chat_model": "fallback"}}

    def model():
        return live_status._default_pipeline_llm(config, _catalog())["model"]

    assert model() == "fallback"
    config["providers"]["telnyx_llm"] = {"chat_model": "canonical"}
    assert model() == "canonical"
    config["providers"][component_key] = {"type": "telnyx", "chat_model": "explicit"}
    assert model() == "explicit"
    pipeline["options"] = {"llm": {"chat_model": "override"}}
    assert model() == "override"


@pytest.mark.asyncio
async def test_delayed_direct_probe_cannot_restore_revoked_proof():
    now = [1.0]
    hub = StatusHub(monotonic_clock=lambda: now[0])
    data = live_status.normalize_probe_results(_minimal_mode_results())
    engine = data["ai_engine"]
    pushed = {**engine, "source": "push"}
    await hub.upsert_components(data)
    started = hub.begin_engine_probe()
    now[0] += 1
    await hub.upsert_components({"ai_engine": {**pushed, "details": {**pushed["details"], "local_full_agent_in_use": True}}})
    now[0] += 1
    await hub.upsert_components(data, engine_probe=started)
    snapshot = await hub.upsert_components({"ai_engine": pushed})
    assert snapshot["components"]["local_ai_server"]["state"] == "degraded"
    now[0] += 1
    snapshot = await hub.upsert_components(data, engine_probe=hub.begin_engine_probe())
    assert snapshot["components"]["local_ai_server"]["state"] == "ready"


def test_alias_keeps_hydrated_type_when_sibling_is_retyped():
    config = _minimal_mode_results()["config"]
    pipeline = config["pipelines"]["local_hybrid_ollama"]
    config["providers"] = {"telnyx_llm": {"type": "ollama", "model": "other", "chat_model": "telnyx"}}
    pipeline.update(llm="telenyx_llm", options={})
    assert live_status._default_pipeline_llm(config, _catalog())["model"] == "telnyx"
    pipeline.update(llm="telnyx_llm")
    assert live_status._default_pipeline_llm(config, _catalog())["model"] == "other"


@pytest.mark.asyncio
async def test_confirming_heartbeats_do_not_starve_direct_health_observations():
    now = [1.0]
    hub = StatusHub(monotonic_clock=lambda: now[0], stale_after_seconds=5)
    data = live_status.normalize_probe_results(_minimal_mode_results())
    pushed = {**data["ai_engine"], "source": "push"}
    for _ in range(4):
        started = hub.begin_engine_probe()
        now[0] += 1
        await hub.upsert_components({"ai_engine": pushed})
        now[0] += 1
        snapshot = await hub.upsert_components(data, engine_probe=started)
        assert snapshot["components"]["local_ai_server"]["state"] == "ready"


@pytest.mark.asyncio
async def test_first_push_limits_pending_probe_even_if_later_push_expands():
    hub = StatusHub()
    data = live_status.normalize_probe_results(_minimal_mode_results())
    engine = data["ai_engine"]
    pushed = {**engine, "source": "push"}
    other = {**engine["details"], "default_target": "q", "pipelines": {"q": {"uses_builtin_llm": False}}}
    probe = hub.begin_engine_probe()
    await hub.upsert_components({"ai_engine": {**pushed, "details": other}})
    await hub.upsert_components(data, engine_probe=probe)
    snapshot = await hub.upsert_components({"ai_engine": pushed})
    assert snapshot["components"]["local_ai_server"]["state"] == "degraded"
    snapshot = await hub.upsert_components(data, engine_probe=hub.begin_engine_probe())
    assert snapshot["components"]["local_ai_server"]["state"] == "ready"


@pytest.mark.asyncio
async def test_usage_lifetime_tracks_oldest_evidence_and_is_not_renewed_by_pushes():
    now = [0.0]
    hub = StatusHub(monotonic_clock=lambda: now[0], stale_after_seconds=5)
    data = live_status.normalize_probe_results(_minimal_mode_results())
    probe = hub.begin_engine_probe()
    now[0] = 2
    first = await hub.upsert_components(data, engine_probe=probe)
    assert first["local_ai_server"]["details"]["pipeline_llm"]["usage_valid_for_ms"] == 3000
    pushed = {name: {**data[name], "source": "push"} for name in ("ai_engine", "local_ai_server")}
    now[0] = 4
    next_snapshot = await hub.upsert_components(pushed)
    assert next_snapshot["local_ai_server"]["details"]["pipeline_llm"]["usage_valid_for_ms"] == 1000
    now[0] = 5
    expired = await hub.upsert_components(pushed)
    llm = expired["local_ai_server"]["details"]["pipeline_llm"]
    assert llm["builtin_llm_needed"] is True
    assert "usage_valid_for_ms" not in llm
    assert "usage_valid_for_ms" not in data["local_ai_server"]["details"]["pipeline_llm"]
    assert first["local_ai_server"]["details"]["pipeline_llm"]["usage_valid_for_ms"] == 3000


@pytest.mark.asyncio
async def test_new_engine_probe_cannot_renew_old_local_observation():
    now = [0.0]
    hub = StatusHub(monotonic_clock=lambda: now[0], stale_after_seconds=5)
    data = live_status.normalize_probe_results(_minimal_mode_results())
    await hub.upsert_components(data)
    now[0] = 4
    snapshot = await hub.upsert_components({"ai_engine": data["ai_engine"]})
    assert snapshot["local_ai_server"]["details"]["pipeline_llm"]["usage_valid_for_ms"] == 1000
    now[0] = 5
    snapshot = await hub.upsert_components({"ai_engine": data["ai_engine"]})
    assert snapshot["local_ai_server"]["details"]["pipeline_llm"]["builtin_llm_needed"] is True

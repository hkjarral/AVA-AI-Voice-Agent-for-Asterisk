"""GET /api/config/vad/resolved (B5): what Auto VAD and barge-in resolve to per configured engine."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import config  # noqa: E402

PROVIDERS = {
    "google_live": {"enabled": True},
    "grok": {"enabled": True},
    "openai_realtime": {"enabled": True},
    "local": {"enabled": True, "type": "full"},
    "deepgram_stt": {"enabled": True},
    "retired": {"enabled": False, "type": "deepgram"},
}
PIPELINES = {"local_hybrid": {"stt": "local_stt", "llm": "openai_llm", "tts": "local_tts"}}


@pytest.fixture
def resolved(monkeypatch):
    state = {"config": {"audio_transport": "audiosocket", "providers": PROVIDERS, "pipelines": PIPELINES},
             "agents": [("front-desk", json.dumps({"no_input": {"timeout_action": "hangup"}})),
                        ("billing", "{}"), ("support", None)]}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: state["config"])
    monkeypatch.setattr(config, "_active_agent_extras", lambda: state["agents"])

    def run():
        return asyncio.run(config.get_vad_resolved())
    return state, run


def by_engine(rows):
    return {row["engine"]: row for row in rows}


def test_route_registered_as_get():
    routes = [r for r in config.router.routes if getattr(r, "path", None) == "/vad/resolved"]
    assert routes and "GET" in routes[0].methods


def test_auto_mode_defaults_and_engine_kinds(resolved):
    _, run = resolved
    body = run()
    assert body["transport"] == "audiosocket" and body["vad_mode"] == "auto"
    vad = by_engine(body["vad_resolved"])
    assert set(vad) == {"google_live", "grok", "openai_realtime", "local", "local_hybrid"}
    assert vad["google_live"]["kind"] == "full_agent" and vad["local"]["kind"] == "full_agent"
    assert vad["local_hybrid"]["kind"] == "pipeline"
    # No shipped provider declares native echo cancellation, so Auto keeps local VAD everywhere.
    assert {row["resolves_to"] for row in vad.values()} == {"local_vad"}


def test_barge_in_fallback_list_and_per_provider_minimum(resolved):
    _, run = resolved
    barge = by_engine(run()["barge_in_resolved"])
    assert barge["grok"] == {"engine": "grok", "kind": "full_agent",
                             "handling": "provider_with_engine_fallback", "fallback_after_ms": 120}
    assert barge["google_live"]["handling"] == "provider_with_engine_fallback"
    assert barge["google_live"]["fallback_after_ms"] == 250  # unlisted override keeps min_ms
    assert barge["openai_realtime"] == {"engine": "openai_realtime", "kind": "full_agent",
                                        "handling": "provider", "fallback_after_ms": None}
    assert barge["local"]["handling"] == "engine"  # local full agent has no native barge-in
    assert barge["local_hybrid"] == {"engine": "local_hybrid", "kind": "pipeline",
                                     "handling": "engine", "fallback_after_ms": None}


def test_provider_mode_and_disabled_fallback(resolved):
    state, run = resolved
    state["config"] = {**state["config"], "vad": {"vad_mode": "provider"},
                       "barge_in": {"provider_fallback_enabled": False, "min_ms": 300}}
    body = run()
    assert body["vad_mode"] == "provider"
    assert {row["resolves_to"] for row in body["vad_resolved"]} == {"provider_vad"}
    assert by_engine(body["barge_in_resolved"])["grok"]["handling"] == "provider"


def test_legacy_use_provider_vad_and_local_mode(resolved):
    state, run = resolved
    state["config"] = {**state["config"], "vad": {"use_provider_vad": True}}
    assert run()["vad_mode"] == "provider"
    state["config"] = {**state["config"], "vad": {"vad_mode": "local"}}
    assert {row["resolves_to"] for row in run()["vad_resolved"]} == {"local_vad"}


def test_inactivity_overrides_counted_by_agent(resolved):
    _, run = resolved
    assert run()["inactivity_overrides"] == {"count": 1, "total_agents": 3, "agents": ["front-desk"]}


def test_agent_store_unreachable_nulls_only_that_block(resolved, monkeypatch):
    _, run = resolved

    def broken():
        raise OSError("database unavailable")
    monkeypatch.setattr(config, "_active_agent_extras", broken)
    body = run()
    assert body["inactivity_overrides"] is None and body["vad_resolved"]

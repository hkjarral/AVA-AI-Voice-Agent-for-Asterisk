"""Validate shipped routes without starting adapters or contacting providers."""
import os
from pathlib import Path
import re
import socket
from unittest.mock import patch

import pytest
import yaml

from src.config import load_config
from src.config.provider_instances import is_full_agent_provider
from src.core.transport_orchestrator import use_default_pipeline
from src.pipelines.orchestrator import (
    PipelineOrchestrator,
    PipelineOrchestratorError,
    selected_pipeline_name,
)

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
GOLDENS = sorted(CONFIG_DIR.glob("ai-agent.golden-*.yaml"))
CONFIGS = [*GOLDENS, CONFIG_DIR / "ai-agent.yaml"]
# Missing providers.deepgram / providers.openai_llm; tracked as F-GOLD2.
EXPECTED_NEGATIVE_GOLDENS = {"ai-agent.golden-cambai.yaml"}
TOKEN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(?::-|:=|-)([^}]*))?\}")


def _synthetic_environment(text):
    # Defaults preserve scalar types and enum choices. Supply every reference,
    # including defaulted tokens, without inheriting the developer environment.
    env = {
        name: fallback if fallback else "synthetic-fixture-value"
        for name, fallback in TOKEN.findall(text)
    }
    env.update({
        "ASTERISK_ARI_USERNAME": "synthetic-ari-user",
        "ASTERISK_ARI_PASSWORD": "synthetic-ari-password",
        "LOCAL_WS_URL": "ws://127.0.0.1:8765",
        "LOCAL_WS_CHUNK_MS": "320",
        "LOCAL_WS_CONNECT_TIMEOUT": "2.0",
        "LOCAL_WS_RESPONSE_TIMEOUT": "10.0",
        "GOOGLE_CLOUD_PROJECT": "synthetic-project",
        "GOOGLE_CLOUD_LOCATION": "us-central1",
        **{name: "synthetic-api-key" for name in (
            "OPENAI_API_KEY", "DEEPGRAM_API_KEY", "GOOGLE_API_KEY",
            "ELEVENLABS_API_KEY", "CAMB_API_KEY", "TELNYX_API_KEY",
            "XAI_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY",
        )},
    })
    assert {name for name, _ in TOKEN.findall(text)} <= env.keys()
    return env


def _no_external_calls(*args, **kwargs):
    raise AssertionError("Config validation must not start adapters or make network calls")


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    # Isolate load_config's external-persona search and local YAML overlays.
    monkeypatch.setitem(load_config.__globals__, "_PROJ_DIR", str(tmp_path))
    monkeypatch.setattr(socket.socket, "connect", _no_external_calls)
    monkeypatch.setattr(socket, "create_connection", _no_external_calls)
    monkeypatch.setattr(PipelineOrchestrator, "_build_component", _no_external_calls)
    monkeypatch.setattr(PipelineOrchestrator, "start", _no_external_calls)

    def load(path, *, missing_openai=False):
        text = path.read_text()
        copied = tmp_path / path.name
        copied.write_text(text)
        env = _synthetic_environment(text)
        if missing_openai:
            env.pop("OPENAI_API_KEY")
        with patch.dict(os.environ, env, clear=True):
            config = load_config(str(copied))
            orchestrator = PipelineOrchestrator(config)
        return config, orchestrator, yaml.safe_load(text)

    return load


def _routed_pipelines(config, raw):
    # Match engine._load_providers eligibility, then context/default selection.
    # Full agents bypass active_pipeline; explicit context pipelines override.
    full_agents = {
        name for name, provider in config.providers.items()
        if not name.endswith(("_stt", "_llm", "_tts"))
        and provider.get("enabled", True)
        and is_full_agent_provider(name, provider)
    }
    for context in [None, *(raw.get("contexts") or {}).values()]:
        context_pipeline = context.get("pipeline") if context else None
        context_provider = context.get("provider") if context else None
        provider = context_provider or config.default_provider
        if use_default_pipeline(context_pipeline, provider, full_agents):
            name = selected_pipeline_name(
                context_pipeline, config.active_pipeline, config.pipelines
            )
            assert name in config.pipelines, f"Unresolved pipeline route: {name}"
            yield name


def test_golden_inventory():
    assert len(GOLDENS) == 9
    assert len(CONFIGS) == 10


@pytest.mark.parametrize("path", CONFIGS, ids=lambda path: path.name)
def test_shipped_routed_pipeline_components_resolve(path, isolated_config):
    config, orchestrator, raw = isolated_config(path)
    routes = set(_routed_pipelines(config, raw))
    if path.name in EXPECTED_NEGATIVE_GOLDENS:
        assert routes, "Expected-negative fixture must actually route a pipeline"
        for name in routes:
            with pytest.raises(PipelineOrchestratorError, match="placeholder adapter"):
                orchestrator._validate_pipeline_entry(name, config.pipelines[name])
        return
    for name in routes:
        # The real registry rejects placeholders; local_stt/local_tts may
        # legitimately hydrate from providers.local rather than duplicate blocks.
        entry = config.pipelines[name]
        orchestrator._validate_pipeline_entry(name, entry)
        for key in (entry.stt, entry.llm, entry.tts):
            family = key.rsplit("_", 1)[0]
            assert key in config.providers or family in config.providers, (
                f"{name}: {key} has no declared provider"
            )


def test_local_hybrid_requires_openai_key(isolated_config):
    config, orchestrator, _ = isolated_config(
        CONFIG_DIR / "ai-agent.golden-local-hybrid.yaml", missing_openai=True
    )
    with pytest.raises(PipelineOrchestratorError, match="openai_llm.*placeholder"):
        orchestrator._validate_pipeline_entry("local_hybrid", config.pipelines["local_hybrid"])


def _openai_llm_block(path):
    match = re.search(rb"^  openai_llm:\n.*?(?=^  \S|^\S)", path.read_bytes(), re.M | re.S)
    assert match is not None, f"Missing providers.openai_llm in {path.name}"
    return match.group()


def test_local_hybrid_openai_block_matches_enabled_default():
    expected = _openai_llm_block(CONFIG_DIR / "ai-agent.yaml")
    assert expected.count(b"    enabled: false\n") == 1
    assert _openai_llm_block(CONFIG_DIR / "ai-agent.golden-local-hybrid.yaml") == (
        expected.replace(b"    enabled: false\n", b"    enabled: true\n")
    )

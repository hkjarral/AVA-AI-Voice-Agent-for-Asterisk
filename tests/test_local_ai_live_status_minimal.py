from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest


LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


def _components(monkeypatch, runtime_mode, *, tts_loaded=True, startup_errors=None):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    server_mod = importlib.import_module("server")
    status = {
        "models": {"stt": {"loaded": True}, "llm": {"loaded": False}, "tts": {"loaded": tts_loaded}},
        "config": {"runtime_mode": runtime_mode, "startup_errors": startup_errors or {}},
    }
    monkeypatch.setattr(server_mod, "build_status_response", lambda _server: dict(status))
    instance = object.__new__(server_mod.LocalAIServer)
    return instance._build_live_status_components()["local_ai_server"]


def test_minimal_push_leaves_route_aware_classification_to_admin(monkeypatch):
    # Older Admin releases cannot check whether an enabled route still needs
    # the built-in LLM. Keep the wire observation conservative across upgrades.
    component = _components(monkeypatch, "minimal")
    assert component["state"] == "degraded"
    assert component["summary"] == "Local AI degraded, 2/3 models loaded"
    assert component["details"]["config"]["runtime_mode"] == "minimal"
    assert component["details"]["models"]["llm"]["loaded"] is False
    assert component["metrics"]["models_total"] == 3


@pytest.mark.parametrize(
    "runtime_mode,tts_loaded,startup_errors",
    [("minimal", False, None), ("minimal", True, {"stt": "model missing"}), ("full", True, None)],
)
def test_required_model_failures_still_degrade(monkeypatch, runtime_mode, tts_loaded, startup_errors):
    component = _components(monkeypatch, runtime_mode, tts_loaded=tts_loaded, startup_errors=startup_errors)
    assert component["state"] == "degraded"

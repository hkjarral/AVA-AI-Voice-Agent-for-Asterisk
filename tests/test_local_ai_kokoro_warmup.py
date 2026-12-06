"""Kokoro synthesizes once at load so the first caller's greeting is not slowed by first-use setup."""

from __future__ import annotations

import asyncio
import importlib
import logging
import sys
from pathlib import Path

import pytest

LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


def _server_module():
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    return importlib.import_module("server")


def _instance(server_mod, tmp_path):
    instance = object.__new__(server_mod.LocalAIServer)
    instance.kokoro_voice = "af_heart"
    instance.kokoro_mode = "local"
    instance.kokoro_api_base_url = ""
    instance.kokoro_model_path = str(tmp_path)
    instance.kokoro_lang = "a"
    instance.startup_errors = {}
    instance.fail_fast = False
    instance._tts_lock = asyncio.Lock()
    return instance


@pytest.mark.asyncio
@pytest.mark.parametrize("warmup_fails", [False, True, "empty"])
async def test_kokoro_is_warmed_up_at_load(monkeypatch, tmp_path, caplog, warmup_fails):
    caplog.set_level(logging.INFO)
    server_mod = _server_module()
    spoken = []

    class _FakeKokoro:
        def __init__(self, **kwargs):
            pass

        def initialize(self):
            return True

        def synthesize(self, text):
            spoken.append(text)
            if warmup_fails == "empty":
                return b""  # the real backend logs and returns b"" when synthesis fails
            if warmup_fails:
                raise RuntimeError("no GPU memory")
            return b"\x00\x00"

    monkeypatch.setattr(server_mod, "KokoroTTSBackend", _FakeKokoro)
    instance = _instance(server_mod, tmp_path)

    await instance._load_kokoro_backend()

    assert spoken == ["Hello."]
    # A failed warm-up is not a failed load.
    assert isinstance(instance.kokoro_backend, _FakeKokoro)
    assert instance.startup_errors == {}
    done = any("warm-up done" in r.getMessage() for r in caplog.records)
    assert done is (warmup_fails is False)

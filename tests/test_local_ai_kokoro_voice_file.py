"""Kokoro with a local model folder uses the voice file from that folder instead of downloading it."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


class _RecordingPipeline:
    def __init__(self):
        self.voices = []

    def __call__(self, text, voice=None):
        self.voices.append(voice)
        return iter(())


@pytest.mark.parametrize("have_file", [True, False])
def test_local_voice_file_used_when_present(tmp_path, have_file):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    mod = importlib.import_module("tts_backends")
    (tmp_path / "voices").mkdir()
    if have_file:
        (tmp_path / "voices" / "af_heart.pt").write_bytes(b"")
    backend = mod.KokoroTTSBackend(voice="af_heart", model_path=str(tmp_path))
    backend._initialized = True
    backend.pipeline = _RecordingPipeline()
    backend.synthesize("Hello")
    expected = str(tmp_path / "voices" / "af_heart.pt") if have_file else "af_heart"
    assert backend.pipeline.voices == [expected]


def test_explicit_voice_path_is_left_alone(tmp_path):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    mod = importlib.import_module("tts_backends")
    backend = mod.KokoroTTSBackend(voice="/voices/custom.pt", model_path=str(tmp_path))
    backend._initialized = True
    backend.pipeline = _RecordingPipeline()
    backend.synthesize("Hello")
    assert backend.pipeline.voices == ["/voices/custom.pt"]

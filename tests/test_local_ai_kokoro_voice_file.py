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
        self.loaded_voice_files = []
        self.local_voice = object()

    def load_single_voice(self, path):
        self.loaded_voice_files.append(path)
        return self.local_voice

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
    expected = backend.pipeline.local_voice if have_file else "af_heart"
    assert backend.pipeline.voices == [expected]
    expected_files = [str(tmp_path / "voices" / "af_heart.pt")] if have_file else []
    assert backend.pipeline.loaded_voice_files == expected_files


def test_explicit_voice_path_is_left_alone(tmp_path):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    mod = importlib.import_module("tts_backends")
    backend = mod.KokoroTTSBackend(voice="/voices/custom.pt", model_path=str(tmp_path))
    backend._initialized = True
    backend.pipeline = _RecordingPipeline()
    backend.synthesize("Hello")
    assert backend.pipeline.voices == ["/voices/custom.pt"]
    assert backend.pipeline.loaded_voice_files == []


def test_comma_in_model_directory_loads_one_local_voice(tmp_path):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    mod = importlib.import_module("tts_backends")
    model_path = tmp_path / "kokoro,backup"
    (model_path / "voices").mkdir(parents=True)
    voice_path = model_path / "voices" / "af_heart.pt"
    voice_path.write_bytes(b"")
    backend = mod.KokoroTTSBackend(voice="af_heart", model_path=str(model_path))
    backend._initialized = True
    backend.pipeline = _RecordingPipeline()

    backend.synthesize("Hello")

    assert backend.pipeline.loaded_voice_files == [str(voice_path)]
    assert backend.pipeline.voices == [backend.pipeline.local_voice]


@pytest.mark.parametrize("voice", ["../outside", "subdir/custom", r"..\outside", "af_heart,af_bella"])
def test_non_bare_voice_is_not_resolved_as_a_local_file(tmp_path, voice):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    mod = importlib.import_module("tts_backends")
    model_path = tmp_path / "model"
    candidate = model_path / "voices" / f"{voice}.pt"
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_bytes(b"")
    backend = mod.KokoroTTSBackend(voice=voice, model_path=str(model_path))
    backend._initialized = True
    backend.pipeline = _RecordingPipeline()

    backend.synthesize("Hello")

    assert backend.pipeline.voices == [voice]
    assert backend.pipeline.loaded_voice_files == []


def test_absolute_voice_without_extension_is_not_resolved_as_a_local_file(tmp_path):
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    mod = importlib.import_module("tts_backends")
    voice = str(tmp_path / "outside")
    Path(f"{voice}.pt").write_bytes(b"")
    backend = mod.KokoroTTSBackend(voice=voice, model_path=str(tmp_path))
    backend._initialized = True
    backend.pipeline = _RecordingPipeline()

    backend.synthesize("Hello")

    assert backend.pipeline.voices == [voice]
    assert backend.pipeline.loaded_voice_files == []

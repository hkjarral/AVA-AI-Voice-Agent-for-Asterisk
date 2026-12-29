"""A live caller waits for at most one Faster-Whisper retry; one-shot jobs keep the library's own retries."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local_ai_server"))

import stt_backends  # noqa: E402

PCM = b"\x00\x00" * 16000


def _backend(device="cpu", **transcribe):
    backend = stt_backends.FasterWhisperSTTBackend(model_size="tiny.en", device=device)
    backend.model, backend._initialized, backend._device = SimpleNamespace(transcribe=Mock(**transcribe)), True, device
    return backend


def _heard(*_args, **_kwargs):
    return iter([SimpleNamespace(text=" Help me! Help me! Help me!")]), None


def _live(backend):
    async def run():
        return await backend.transcribe_live_pcm16(PCM, asyncio.Lock())

    return asyncio.run(run())


def test_a_live_utterance_gets_at_most_one_retry_and_keeps_every_word():
    backend = _backend(side_effect=_heard)
    assert _live(backend) == "Help me! Help me! Help me!"
    assert backend.model.transcribe.call_args.kwargs["temperature"] == (0.0, 0.4)


def test_the_cpu_retry_after_a_full_gpu_has_the_same_limit():
    backend = _backend("cuda", side_effect=RuntimeError("CUDA out of memory"))
    backend._cpu_model = SimpleNamespace(transcribe=Mock(side_effect=_heard))
    assert _live(backend) == "Help me! Help me! Help me!"
    assert backend._cpu_model.transcribe.call_args.kwargs == backend.model.transcribe.call_args.kwargs
    assert backend._cpu_model.transcribe.call_args.kwargs["temperature"] == (0.0, 0.4)


@pytest.mark.parametrize("language", [None, "en"])
def test_one_shot_transcription_keeps_the_library_default(language):
    backend = _backend(side_effect=_heard)
    assert backend.transcribe_pcm16(PCM, language=language) == "Help me! Help me! Help me!"
    assert "temperature" not in backend.model.transcribe.call_args.kwargs

"""Local AI TTS downsampling must not alias high frequencies into the telephone band."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("audioop")

LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


def _audio_processor():
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    return importlib.import_module("audio_processor")


def _tone(freq_hz: float, rate: int = 24000, seconds: float = 1.0) -> bytes:
    t = np.arange(int(rate * seconds)) / rate
    return (np.sin(2 * np.pi * freq_hz * t) * 8000).astype("<i2").tobytes()


def _rms(pcm: bytes) -> float:
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    return float(np.sqrt(np.mean(samples**2)))


def test_sibilant_band_does_not_fold_into_8k_output():
    mod = _audio_processor()
    # 5.5 kHz is above the 4 kHz Nyquist of 8 kHz audio. Unfiltered, it aliases to 2.5 kHz at
    # almost full level; filtered, it should be gone.
    out = mod._ratecv(_tone(5500), 24000, 8000)
    assert _rms(out) < 100


def test_speech_band_passes_through_unchanged_in_level():
    mod = _audio_processor()
    src = _tone(1000)
    out = mod._ratecv(src, 24000, 8000)
    assert len(out) == pytest.approx(len(src) / 3, abs=4)
    assert _rms(out) == pytest.approx(_rms(src), rel=0.02)


def test_upsampling_is_not_filtered():
    mod = _audio_processor()
    src = _tone(500, rate=8000)
    out = mod._ratecv(src, 8000, 16000)
    assert _rms(out) == pytest.approx(_rms(src), rel=0.02)


def test_pcm16_to_ulaw_8k_uses_the_filter():
    mod = _audio_processor()
    ulaw = mod.AudioProcessor.pcm16_to_ulaw_8k(_tone(5500), 24000)
    import audioop

    assert _rms(audioop.ulaw2lin(ulaw, 2)) < 150


def test_empty_input_is_safe():
    mod = _audio_processor()
    assert mod._ratecv(b"", 24000, 8000) == b""

"""Local AI TTS downsampling must not alias high frequencies into the telephone band."""

from __future__ import annotations

import importlib
import io
import sys
import wave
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


def _wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


@pytest.mark.parametrize("input_rate", [16000, 24000, 44100])
@pytest.mark.parametrize("sample_count", [1, 24, 128, 129, 130])
def test_short_tts_buffers_preserve_duration(input_rate, sample_count):
    import audioop

    mod = _audio_processor()
    src = b"\x01\x00" * sample_count
    expected_samples = len(audioop.ratecv(src, 2, 1, input_rate, 8000, None)[0]) // 2
    assert len(mod._ratecv(src, input_rate, 8000)) == expected_samples * 2
    assert len(mod.AudioProcessor.pcm16_to_ulaw_8k(src, input_rate)) == expected_samples
    assert len(mod.AudioProcessor.convert_to_ulaw_8k(_wav(src, input_rate), input_rate)) == expected_samples
    assert len(mod.AudioProcessor.resample_audio(src, input_rate, 8000, antialias=True)) == expected_samples * 2


def test_wav_to_ulaw_8k_uses_the_filter():
    import audioop

    mod = _audio_processor()
    src = _tone(5500)
    ulaw = mod.AudioProcessor.convert_to_ulaw_8k(_wav(src, 24000), 24000)
    assert len(ulaw) == 8000
    assert _rms(audioop.ulaw2lin(ulaw, 2)) < 150


def test_whole_clip_pcm_resample_can_opt_into_filtering():
    mod = _audio_processor()
    out = mod.AudioProcessor.resample_audio(_tone(5500), 24000, 8000, antialias=True)
    assert len(out) == 16000
    assert _rms(out) < 100


def test_streaming_resample_retains_legacy_packet_samples():
    import audioop

    mod = _audio_processor()
    t = np.arange(16000) / 16000
    src = (np.cos(2 * np.pi * 1000 * t) * 8000).astype("<i2").tobytes()
    # 20 ms packets: an integer-ratio stream previously matched the whole clip.
    # Applying a zero-padded FIR to each packet introduces boundary transients.
    packets = [src[i:i + 640] for i in range(0, len(src), 640)]
    out = b"".join(mod.AudioProcessor.resample_audio(p, 16000, 8000) for p in packets)
    expected, _ = audioop.ratecv(src, 2, 1, 16000, 8000, None)
    assert out == expected


def test_filtered_resample_failure_preserves_original_for_sox(monkeypatch):
    mod = _audio_processor()
    src = _tone(1000, seconds=0.01)

    def fail_filter(*_args, **_kwargs):
        raise RuntimeError("filter failure")

    def fake_sox(cmd, **_kwargs):
        assert Path(cmd[cmd.index("-c") + 2]).read_bytes() == src
        Path(cmd[-1]).write_bytes(b"converted")

    monkeypatch.setattr(mod, "_ratecv", fail_filter)
    monkeypatch.setattr(mod.subprocess, "run", fake_sox)
    assert mod.AudioProcessor.resample_audio(src, 24000, 8000, antialias=True) == b"converted"

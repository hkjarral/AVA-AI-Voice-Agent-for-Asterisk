from __future__ import annotations

import os
from urllib.parse import urlsplit
from constants import kokoro_voice_language
from dataclasses import dataclass, field
from typing import List, Optional


def _parse_bool(raw: Optional[str], default: bool = False) -> bool:
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "y", "on"):
        return True
    if value in ("0", "false", "no", "n", "off"):
        return False
    return default


def _parse_float(raw: Optional[str], default: float = 0.0) -> float:
    if raw is None:
        return default
    try:
        return float(raw)
    except (ValueError, TypeError):
        return default


def _parse_int(raw: Optional[str], default: int = 0) -> int:
    if raw is None:
        return default
    try:
        return int(raw)
    except (ValueError, TypeError):
        return default


def _check_remote_llm_url(raw: str) -> None:
    """Reject a LOCAL_LLM_BASE_URL that is not a plain http(s)://host[:port][/path].

    The message never echoes the URL: it may carry credentials.
    """
    problem = None
    try:
        parts = urlsplit(raw)
        parts.port  # raises ValueError on a malformed port
        if parts.scheme not in ("http", "https") or not parts.hostname:
            problem = "must be an http:// or https:// URL with a host"
        elif "@" in parts.netloc:
            problem = "must not contain a user name or password; use LOCAL_LLM_API_KEY"
        elif parts.query or parts.fragment or "?" in raw or "#" in raw:
            problem = "must not contain a query or fragment"
    except ValueError:
        problem = "is not a valid URL"
    if problem:
        raise ValueError(f"LOCAL_LLM_BASE_URL {problem} (LOCAL_LLM_BACKEND=openai_compatible)")


def llama_chat_format_override(raw: Optional[str]) -> Optional[str]:
    """Return the explicit llama.cpp chat handler, if one was requested.

    ``auto`` keeps AVA on its structured chat-completion path while allowing
    llama.cpp to select the chat template embedded in the GGUF metadata.  An
    empty value retains AVA's legacy raw-completion behavior for compatibility.
    """
    value = (raw or "").strip()
    if value.lower() == "auto":
        return None
    return value or None


def _env_with_legacy_alias(primary: str, legacy: str, default: str) -> str:
    """Read a documented environment key while preserving an older alias.

    The documented key always wins when both are present.  Keeping this helper
    side-effect free makes configuration parsing deterministic and easy to test;
    startup diagnostics can report legacy-key usage separately.
    """
    primary_value = os.getenv(primary)
    if primary_value is not None:
        return primary_value
    legacy_value = os.getenv(legacy)
    if legacy_value is not None:
        return legacy_value
    return default


@dataclass(frozen=True)
class LocalAIConfig:
    runtime_mode: str = "full"
    ws_host: str = "127.0.0.1"
    ws_port: int = 8765
    ws_auth_token: str = ""

    mock_models: bool = False
    fail_fast: bool = False

    stt_backend: str = "vosk"
    stt_model_path: str = "/app/models/stt/vosk-model-en-us-0.22"

    sherpa_model_path: str = "/app/models/stt/sherpa"
    sherpa_model_type: str = "online"
    sherpa_vad_model_path: str = ""
    sherpa_vad_threshold: float = 0.35
    sherpa_vad_min_silence_ms: int = 700
    sherpa_vad_min_speech_ms: int = 200
    sherpa_offline_preroll_ms: int = 350
    # SenseVoice models (auto-detected in Sherpa offline mode)
    sherpa_sense_voice_language: str = "auto"
    sherpa_sense_voice_use_itn: bool = True
    tone_model_path: str = "/app/models/stt/t-one"
    tone_decoder_type: str = "beam_search"
    tone_kenlm_path: str = ""
    faster_whisper_model: str = "base"
    faster_whisper_device: str = "cpu"
    faster_whisper_compute: str = "int8"
    faster_whisper_language: str = "en"

    whisper_cpp_model_path: str = "/app/models/stt/ggml-base.en.bin"
    whisper_cpp_language: str = "en"

    kroko_url: str = "wss://app.kroko.ai/api/v1/transcripts/streaming"
    kroko_api_key: str = ""
    kroko_language: str = "en-US"
    kroko_model_path: str = "/app/models/kroko/kroko-en-v1.0.onnx"
    kroko_embedded: bool = False
    kroko_port: int = 6006

    # Default model: Qwen 2.5-1.5B Instruct (best CPU voice model).
    # Phi-3-mini (3.8B) is too slow on CPU (~0.8 tok/s). Qwen 2.5-1.5B
    # achieves ~15-30 tok/s with good tool calling and chatml format.
    llm_model_path: str = "/app/models/llm/qwen2.5-1.5b-instruct-q4_k_m.gguf"
    llm_threads: int = 4
    # NOTE: 768 is intentionally small for latency, but it is often too small for
    # realistic system prompts (e.g. demo contexts). We keep the dataclass default
    # conservative and choose a smarter default in from_env() based on GPU availability.
    llm_context: int = 768
    llm_batch: int = 128
    llm_max_tokens: int = 64
    llm_temperature: float = 0.4
    llm_top_p: float = 0.85
    llm_repeat_penalty: float = 1.05
    llm_gpu_layers: int = 0
    llm_system_prompt: str = (
        "You are a helpful AI voice assistant. Respond naturally and conversationally to the caller."
    )
    # Stop tokens for ChatML format (Qwen 2.5, Phi-3, Hermes, etc.)
    # Also includes Phi-specific tokens for backward compatibility.
    llm_stop_tokens: List[str] = field(
        default_factory=lambda: ["<|im_end|>", "<|endoftext|>", "<|user|>", "<|assistant|>", "<|end|>"]
    )
    llm_use_mlock: bool = False
    llm_infer_timeout_sec: float = 20.0
    llm_chat_format: str = ""
    # llama_cpp loads llm_model_path in-process; openai_compatible sends LLM
    # requests to an external OpenAI-compatible server (e.g. llama-server).
    llm_backend: str = "llama_cpp"
    llm_base_url: str = ""
    llm_remote_model: str = ""
    llm_api_key: str = ""
    llm_voice_preamble: str = (
        "You are a voice assistant on a phone call. "
        "Keep responses short and conversational. "
        "Do not use markdown, bullet points, numbered lists, or any visual formatting. "
        "Speak naturally as if talking to someone on the phone. "
        "Treat each call as a new session. Do not claim to remember previous calls "
        "unless their details are explicitly included in the current prompt."
    )
    tool_gateway_enabled: bool = True

    tts_backend: str = "piper"
    tts_model_path: str = "/app/models/tts/en_US-lessac-medium.onnx"

    melotts_voice: str = "EN-US"
    melotts_device: str = "cpu"
    melotts_speed: float = 1.0

    kokoro_voice: str = "af_heart"
    kokoro_mode: str = "local"
    kokoro_lang: str = "a"
    kokoro_model_path: str = "/app/models/tts/kokoro"
    kokoro_api_base_url: str = ""
    kokoro_api_key: str = ""
    kokoro_api_model: str = "model"

    silero_speaker: str = "xenia"
    silero_language: str = "ru"
    silero_model_id: str = "v3_1_ru"
    silero_sample_rate: int = 8000
    silero_model_path: str = "/app/models/tts/silero"

    # Matcha-TTS (via sherpa-onnx) — fast, high-quality CPU TTS
    matcha_model_path: str = "/app/models/tts/matcha-icefall-en_US-ljspeech/model-steps-3.onnx"
    matcha_vocoder_path: str = "/app/models/tts/matcha-icefall-en_US-ljspeech/hifigan_v2.onnx"
    matcha_speed: float = 1.0
    matcha_sid: int = 0

    # ── Latency optimization settings ──

    # Silero 8kHz direct µ-law: skip resampling when native rate matches telephony.
    # WARNING: Silero TTS community models use CC-NC-BY licensing.
    # Verify compatibility with your deployment's commercial terms before enabling.
    silero_direct_mulaw: bool = True

    # Filler audio: emit a fast eSpeak NG phrase before LLM inference.
    enable_filler_audio: bool = False
    filler_phrases: List[str] = field(default_factory=lambda: [
        "One moment please.",
        "Let me check on that.",
        "Sure thing.",
        "Just a moment.",
    ])
    filler_voice: str = "en"
    filler_speed: int = 160

    # LLM streaming → TTS overlap: stream LLM tokens sentence-by-sentence to TTS.
    llm_streaming_tts_overlap: bool = True

    # TTS phrase cache: cache TTS output for repeated short phrases.
    tts_phrase_cache_enabled: bool = False
    tts_phrase_cache_max_text_len: int = 200

    # Speculative LLM on stable partial transcripts.
    speculative_llm_enabled: bool = False
    speculative_llm_max_tokens: int = 32
    speculative_llm_stability_ms: int = 300

    # Comfort noise: send low-level noise frames instead of silence during gaps.
    comfort_noise_enabled: bool = False

    stt_idle_ms: int = 5000
    # Telephony-friendly utterance segmentation for batch STT backends (Whisper family).
    # These are intentionally separate from stt_idle_ms (which is used by some streaming backends)
    # so we can tune Whisper segmentation without affecting Vosk/Sherpa/Kroko behavior.
    stt_segment_energy_threshold: int = 1200
    stt_segment_preroll_ms: int = 200
    stt_segment_min_ms: int = 250
    stt_segment_silence_ms: int = 500
    stt_segment_max_ms: int = 12000

    @classmethod
    def from_env(cls) -> "LocalAIConfig":
        default_threads = max(1, min(16, os.cpu_count() or 1))

        # Default runtime mode:
        # - If LOCAL_AI_MODE is explicitly set, respect it.
        # - Otherwise, default to minimal mode when GPU is not detected (GPU_AVAILABLE=false),
        #   so CPU-only systems come up reliably without requiring any LLM model files.
        raw_runtime_mode = (os.getenv("LOCAL_AI_MODE") or "").strip().lower()
        if raw_runtime_mode:
            runtime_mode = raw_runtime_mode
        else:
            runtime_mode = (
                "full"
                if _parse_bool(os.getenv("GPU_AVAILABLE", "0"), default=False)
                else "minimal"
            )

        stop_tokens = [
            token.strip()
            for token in (
                os.getenv("LOCAL_LLM_STOP_TOKENS", "<|user|>,<|assistant|>,<|end|>") or ""
            ).split(",")
            if token.strip()
        ] or ["<|user|>", "<|assistant|>", "<|end|>"]

        # Default context window:
        # - If LOCAL_LLM_CONTEXT is set, respect it.
        # - Otherwise, if GPU is available (per preflight), default larger so typical
        #   system prompts don't exceed n_ctx and crash llama.cpp.
        llm_backend = (os.getenv("LOCAL_LLM_BACKEND") or "").strip().lower() or "llama_cpp"
        if llm_backend not in ("llama_cpp", "openai_compatible"):
            # Fail like a bad LOCAL_LLM_CONTEXT does: a typo must not silently run without the remote LLM.
            raise ValueError(
                f"Unknown LOCAL_LLM_BACKEND={llm_backend!r}; use 'llama_cpp' or 'openai_compatible'"
            )
        llm_base_url = (os.getenv("LOCAL_LLM_BASE_URL", "") or "").strip()
        if llm_backend == "openai_compatible":
            _check_remote_llm_url(llm_base_url)
        raw_llm_context = (os.getenv("LOCAL_LLM_CONTEXT") or "").strip()
        if raw_llm_context:
            llm_context = int(raw_llm_context)
        elif llm_backend == "openai_compatible":
            # Prompts are trimmed to this budget; match a typical llama-server slot (-c 16384 -np 2).
            llm_context = 8192
        else:
            llm_context = 2048 if _parse_bool(os.getenv("GPU_AVAILABLE", "0"), default=False) else 768
        if llm_backend == "openai_compatible" and llm_context < 512:
            # Below this the 128-token prompt floor plus a reply cannot fit, and a remote server rejects the request.
            raise ValueError(
                "LOCAL_LLM_CONTEXT must be at least 512 with LOCAL_LLM_BACKEND=openai_compatible; "
                "set it to the server's per-slot context"
            )

        llm_chat_format = (os.getenv("LOCAL_LLM_CHAT_FORMAT", "") or "").strip()
        if llm_backend == "openai_compatible" and not llm_chat_format:
            # The remote server applies its own chat template.
            llm_chat_format = "auto"

        # Backward-compatibility aliases for older UI keys.
        whisper_cpp_model_path = (
            os.getenv("WHISPER_CPP_MODEL_PATH")
            or os.getenv("LOCAL_WHISPER_CPP_MODEL_PATH")
            or "/app/models/stt/ggml-base.en.bin"
        )
        stt_idle_ms_raw = (
            os.getenv("LOCAL_STT_IDLE_MS")
            or os.getenv("LOCAL_STT_IDLE_TIMEOUT_MS")
            or "5000"
        )

        return cls(
            runtime_mode=runtime_mode,
            ws_host=os.getenv("LOCAL_WS_HOST", "127.0.0.1"),
            ws_port=int(os.getenv("LOCAL_WS_PORT", "8765")),
            ws_auth_token=(os.getenv("LOCAL_WS_AUTH_TOKEN", "") or "").strip(),
            mock_models=_parse_bool(os.getenv("LOCAL_AI_MOCK_MODELS", "0")),
            fail_fast=_parse_bool(os.getenv("LOCAL_AI_FAIL_FAST", "0")),
            stt_backend=(os.getenv("LOCAL_STT_BACKEND", "vosk") or "vosk").strip().lower(),
            stt_model_path=os.getenv(
                "LOCAL_STT_MODEL_PATH", "/app/models/stt/vosk-model-en-us-0.22"
            ),
            sherpa_model_path=os.getenv("SHERPA_MODEL_PATH", "/app/models/stt/sherpa"),
            sherpa_model_type=(os.getenv("SHERPA_MODEL_TYPE", "online") or "online").strip().lower(),
            sherpa_vad_model_path=os.getenv("SHERPA_VAD_MODEL_PATH", ""),
            sherpa_vad_threshold=_parse_float(os.getenv("SHERPA_VAD_THRESHOLD"), 0.35),
            sherpa_vad_min_silence_ms=_parse_int(os.getenv("SHERPA_VAD_MIN_SILENCE_MS"), 700),
            sherpa_vad_min_speech_ms=_parse_int(os.getenv("SHERPA_VAD_MIN_SPEECH_MS"), 200),
            sherpa_offline_preroll_ms=_parse_int(os.getenv("SHERPA_OFFLINE_PREROLL_MS"), 350),
            sherpa_sense_voice_language=(os.getenv("SHERPA_SENSE_VOICE_LANGUAGE", "auto") or "auto").strip().lower(),
            sherpa_sense_voice_use_itn=_parse_bool(os.getenv("SHERPA_SENSE_VOICE_USE_ITN"), default=True),
            tone_model_path=os.getenv("TONE_MODEL_PATH", "/app/models/stt/t-one"),
            tone_decoder_type=(os.getenv("TONE_DECODER_TYPE", "beam_search") or "beam_search").strip().lower(),
            tone_kenlm_path=os.getenv("TONE_KENLM_PATH", ""),
            faster_whisper_model=os.getenv("FASTER_WHISPER_MODEL", "base"),
            faster_whisper_device=os.getenv("FASTER_WHISPER_DEVICE", "cpu"),
            faster_whisper_compute=os.getenv("FASTER_WHISPER_COMPUTE_TYPE", "int8"),
            faster_whisper_language=os.getenv("FASTER_WHISPER_LANGUAGE", "en"),
            whisper_cpp_model_path=whisper_cpp_model_path,
            whisper_cpp_language=os.getenv("WHISPER_CPP_LANGUAGE", "en"),
            kroko_url=os.getenv(
                "KROKO_URL",
                "wss://app.kroko.ai/api/v1/transcripts/streaming",
            ),
            kroko_api_key=os.getenv("KROKO_API_KEY", ""),
            kroko_language=os.getenv("KROKO_LANGUAGE", "en-US"),
            kroko_model_path=os.getenv(
                "KROKO_MODEL_PATH", "/app/models/kroko/kroko-en-v1.0.onnx"
            ),
            kroko_embedded=_parse_bool(os.getenv("KROKO_EMBEDDED", "0")),
            kroko_port=int(os.getenv("KROKO_PORT", "6006")),
            llm_model_path=os.getenv(
                "LOCAL_LLM_MODEL_PATH",
                "/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf",
            ),
            llm_threads=int(os.getenv("LOCAL_LLM_THREADS", str(default_threads))),
            llm_context=llm_context,
            llm_batch=int(os.getenv("LOCAL_LLM_BATCH", "128")),
            llm_max_tokens=int(os.getenv("LOCAL_LLM_MAX_TOKENS", "64")),
            llm_temperature=float(os.getenv("LOCAL_LLM_TEMPERATURE", "0.4")),
            llm_top_p=float(os.getenv("LOCAL_LLM_TOP_P", "0.85")),
            llm_repeat_penalty=float(os.getenv("LOCAL_LLM_REPEAT_PENALTY", "1.05")),
            llm_gpu_layers=int(os.getenv("LOCAL_LLM_GPU_LAYERS", "0")),
            llm_system_prompt=os.getenv(
                "LOCAL_LLM_SYSTEM_PROMPT",
                "You are a helpful AI voice assistant. Respond naturally and conversationally to the caller.",
            ),
            llm_stop_tokens=stop_tokens,
            llm_use_mlock=_parse_bool(os.getenv("LOCAL_LLM_USE_MLOCK", "0")),
            llm_infer_timeout_sec=float(os.getenv("LOCAL_LLM_INFER_TIMEOUT_SEC", "20.0")),
            llm_chat_format=llm_chat_format,
            llm_backend=llm_backend,
            llm_base_url=llm_base_url,
            llm_remote_model=(os.getenv("LOCAL_LLM_MODEL", "") or "").strip(),
            llm_api_key=(os.getenv("LOCAL_LLM_API_KEY", "") or "").strip(),
            llm_voice_preamble=os.getenv(
                "LOCAL_LLM_VOICE_PREAMBLE",
                "You are a voice assistant on a phone call. "
                "Keep responses short and conversational. "
                "Do not use markdown, bullet points, numbered lists, or any visual formatting. "
                "Speak naturally as if talking to someone on the phone. "
                "Treat each call as a new session. Do not claim to remember previous calls "
                "unless their details are explicitly included in the current prompt.",
            ),
            tool_gateway_enabled=_parse_bool(os.getenv("LOCAL_TOOL_GATEWAY_ENABLED", "1"), default=True),
            tts_backend=(os.getenv("LOCAL_TTS_BACKEND", "piper") or "piper").strip().lower(),
            tts_model_path=os.getenv(
                "LOCAL_TTS_MODEL_PATH", "/app/models/tts/en_US-lessac-medium.onnx"
            ),
            melotts_voice=os.getenv("MELOTTS_VOICE", "EN-US"),
            melotts_device=os.getenv("MELOTTS_DEVICE", "cpu"),
            melotts_speed=float(os.getenv("MELOTTS_SPEED", "1.0")),
            kokoro_voice=os.getenv("KOKORO_VOICE") or os.getenv("LOCAL_TTS_VOICE", "af_heart"),
            kokoro_mode=(os.getenv("KOKORO_MODE", "local") or "local").strip().lower(),
            kokoro_lang=os.getenv("KOKORO_LANG") or kokoro_voice_language(os.getenv("KOKORO_VOICE") or os.getenv("LOCAL_TTS_VOICE", "af_heart")) or "a",
            kokoro_model_path=os.getenv("KOKORO_MODEL_PATH", "/app/models/tts/kokoro"),
            kokoro_api_base_url=(os.getenv("KOKORO_API_BASE_URL", "") or "").strip(),
            kokoro_api_key=(os.getenv("KOKORO_API_KEY", "") or "").strip(),
            kokoro_api_model=(os.getenv("KOKORO_API_MODEL", "model") or "model").strip(),
            silero_speaker=os.getenv("SILERO_SPEAKER", "xenia"),
            silero_language=os.getenv("SILERO_LANGUAGE", "ru"),
            silero_model_id=os.getenv("SILERO_MODEL_ID", "v3_1_ru"),
            silero_sample_rate=_parse_int(os.getenv("SILERO_SAMPLE_RATE"), 8000),
            silero_model_path=os.getenv("SILERO_MODEL_PATH", "/app/models/tts/silero"),
            matcha_model_path=os.getenv("MATCHA_MODEL_PATH", "/app/models/tts/matcha/model.onnx"),
            matcha_vocoder_path=os.getenv("MATCHA_VOCODER_PATH", "/app/models/tts/matcha/vocos.onnx"),
            matcha_speed=float(os.getenv("MATCHA_SPEED", "1.0")),
            matcha_sid=int(os.getenv("MATCHA_SID", "0")),
            silero_direct_mulaw=_parse_bool(os.getenv("SILERO_DIRECT_MULAW", "1"), default=True),
            enable_filler_audio=_parse_bool(os.getenv("LOCAL_ENABLE_FILLER_AUDIO", "0")),
            filler_phrases=[
                p.strip()
                for p in (
                    os.getenv("LOCAL_FILLER_PHRASES", "One moment please.,Let me check on that.,Sure thing.,Just a moment.") or ""
                ).split(",")
                if p.strip()
            ] or ["One moment please.", "Let me check on that.", "Sure thing.", "Just a moment."],
            filler_voice=os.getenv("LOCAL_FILLER_VOICE", "en"),
            filler_speed=_parse_int(os.getenv("LOCAL_FILLER_SPEED"), 160),
            llm_streaming_tts_overlap=_parse_bool(os.getenv("LOCAL_LLM_STREAMING_TTS_OVERLAP", "1"), default=True),
            tts_phrase_cache_enabled=_parse_bool(
                _env_with_legacy_alias(
                    "LOCAL_TTS_PHRASE_CACHE_ENABLED",
                    "LOCAL_TTS_PHRASE_CACHE",
                    "0",
                )
            ),
            tts_phrase_cache_max_text_len=_parse_int(os.getenv("LOCAL_TTS_PHRASE_CACHE_MAX_LEN"), 200),
            speculative_llm_enabled=_parse_bool(os.getenv("LOCAL_SPECULATIVE_LLM", "0")),
            speculative_llm_max_tokens=_parse_int(os.getenv("LOCAL_SPECULATIVE_LLM_MAX_TOKENS"), 32),
            speculative_llm_stability_ms=_parse_int(os.getenv("LOCAL_SPECULATIVE_LLM_STABILITY_MS"), 300),
            comfort_noise_enabled=_parse_bool(os.getenv("LOCAL_COMFORT_NOISE", "0")),
            stt_idle_ms=int(stt_idle_ms_raw),
            stt_segment_energy_threshold=int(os.getenv("LOCAL_STT_SEGMENT_ENERGY_THRESHOLD", "1200")),
            stt_segment_preroll_ms=int(os.getenv("LOCAL_STT_SEGMENT_PREROLL_MS", "200")),
            stt_segment_min_ms=int(os.getenv("LOCAL_STT_SEGMENT_MIN_MS", "250")),
            stt_segment_silence_ms=int(os.getenv("LOCAL_STT_SEGMENT_SILENCE_MS", "500")),
            stt_segment_max_ms=int(os.getenv("LOCAL_STT_SEGMENT_MAX_MS", "12000")),
        )

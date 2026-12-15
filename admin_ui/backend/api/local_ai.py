"""
Local AI Server Model Management API

Endpoints for:
- Enumerating available models (STT, TTS, LLM)
- Switching active model with hot-reload support
- Getting current model status
"""

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field
from typing import List, Dict, Optional, Any, Literal
import os
import json
import base64
import math
import re
import uuid
import struct
import yaml
import asyncio
import websockets
import shutil
import time
from services.config_actor import run_actor_io
from services.env_writes import upsert_env_vars

router = APIRouter()
_model_switch_lock = asyncio.Lock()

DISK_WARNING_BYTES = 10 * 1024 * 1024 * 1024  # 10 GB
DISK_BUILD_BLOCK_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB (hard stop for image builds)
DISK_BUILD_BLOCK_BYTES_MELOTTS = 12 * 1024 * 1024 * 1024  # 12 GB (MeloTTS rebuilds pull larger deps)


def _auto_detect_kroko_model() -> Optional[str]:
    """
    Auto-detect the first available Kroko model file in models/kroko/.
    Returns the container path (e.g., /app/models/kroko/model.data) or None.
    """
    from settings import PROJECT_ROOT
    kroko_dir = os.path.join(PROJECT_ROOT, "models", "kroko")
    if not os.path.exists(kroko_dir):
        return None
    for item in os.listdir(kroko_dir):
        if item.lower().endswith(".data") or item.lower().endswith(".onnx"):
            # Return container path (models dir is mounted at /app/models)
            return f"/app/models/kroko/{item}"
    return None


def _auto_detect_kokoro_model() -> Optional[str]:
    """
    Auto-detect Kokoro model directory in models/tts/kokoro/.
    Returns the container path or None.
    """
    from settings import PROJECT_ROOT
    kokoro_dir = os.path.join(PROJECT_ROOT, "models", "tts", "kokoro")
    if os.path.exists(kokoro_dir) and os.path.isdir(kokoro_dir):
        return "/app/models/tts/kokoro"
    return None


def _format_bytes(num_bytes: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(max(0, int(num_bytes)))
    unit = 0
    while size >= 1024 and unit < len(units) - 1:
        size /= 1024.0
        unit += 1
    if unit <= 1:
        return f"{int(size)} {units[unit]}"
    return f"{size:.1f} {units[unit]}"


def _disk_build_preflight(
    path: str,
    *,
    min_free_bytes: int = DISK_BUILD_BLOCK_BYTES,
    warn_free_bytes: int = DISK_WARNING_BYTES,
) -> tuple[bool, Optional[str]]:
    """
    Returns (ok, warning_or_error_message).
    - Warns when free space < warn_free_bytes.
    - Blocks when free space < min_free_bytes.
    """
    try:
        _, _, free = shutil.disk_usage(path)
    except Exception:
        return True, None

    if free < min_free_bytes:
        return (
            False,
            "Insufficient disk space for rebuild: "
            f"free={_format_bytes(free)} required={_format_bytes(min_free_bytes)} (path={path}). "
            "Free disk space (for example: docker system prune -af) and retry.",
        )
    if free < warn_free_bytes:
        return True, f"Low disk space: only {_format_bytes(free)} free (path={path})."
    return True, None


def _truthy(raw: Optional[str]) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _map_cuda_runtime_issue(raw_reason: Optional[str]) -> str:
    text = (raw_reason or "").strip()
    low = text.lower()

    if not text:
        return "runtime GPU probe unavailable"
    if "driver version is insufficient" in low:
        return "CUDA driver/runtime mismatch"
    if "nvidia-smi not found" in low or "libcuda" in low:
        return "NVIDIA runtime not available in container"
    if "no cuda-capable device" in low or "cuda device not available" in low:
        return "No CUDA-capable device available to container"
    if "out of memory" in low and "cuda" in low:
        return "CUDA out of memory"
    if "cublas" in low or "cudnn" in low:
        return "CUDA dependency mismatch (cuBLAS/cuDNN)"
    if "cuda" in low:
        return "CUDA runtime unavailable"
    return text


class ModelInfo(BaseModel):
    """Information about a single model."""
    id: str
    name: str
    path: str
    type: str  # stt, tts, llm
    backend: Optional[str] = None  # vosk, sherpa, kroko, piper, kokoro
    size_mb: Optional[float] = None
    voice_files: Optional[Dict[str, str]] = None  # For Kokoro voices
    voice_languages: Optional[Dict[str, str]] = None
    voice_lang_codes: Optional[Dict[str, str]] = None
    chat_format: Optional[str] = None  # llama-cpp-python chat template (LLM only)


class AvailableModels(BaseModel):
    """All available models grouped by type."""
    stt: Dict[str, List[ModelInfo]]  # Grouped by backend
    tts: Dict[str, List[ModelInfo]]  # Grouped by backend
    llm: List[ModelInfo]


class SwitchModelRequest(BaseModel):
    """Request to switch model."""
    model_config = {"protected_namespaces": ()}
    model_type: str  # stt, tts, llm
    backend: Optional[str] = None  # For STT/TTS: vosk, sherpa, kroko, piper, kokoro
    model_path: Optional[str] = None  # For models with paths
    voice: Optional[str] = None  # For Kokoro TTS
    language: Optional[str] = None  # For Kroko STT
    faster_whisper_language: Optional[str] = None  # Language code for Faster-Whisper (e.g., en, ru)
    faster_whisper_device: Optional[str] = None  # cpu, cuda, auto
    faster_whisper_compute_type: Optional[str] = None  # int8, float16, float32
    whisper_cpp_language: Optional[str] = None  # Language code for Whisper.cpp (e.g., en, ru)
    tone_model_path: Optional[str] = None
    tone_decoder_type: Optional[str] = None  # beam_search | greedy
    tone_kenlm_path: Optional[str] = None
    # Kroko embedded tuning (optional)
    kroko_embedded: Optional[bool] = None
    kroko_port: Optional[int] = None
    kroko_url: Optional[str] = None
    # Sherpa explicit path (optional; preferred over model_path)
    sherpa_model_path: Optional[str] = None
    sherpa_model_type: Optional[str] = None  # online (streaming) | offline (VAD-gated)
    sherpa_vad_model_path: Optional[str] = None  # Required when sherpa_model_type=offline
    sherpa_sense_voice_language: Optional[str] = None  # auto | zh | en | ja | ko | yue (SenseVoice only)
    sherpa_sense_voice_use_itn: Optional[bool] = None  # punctuation/inverse text normalization (SenseVoice only)
    # Whisper.cpp explicit path (optional; preferred over model_path)
    whisper_cpp_model_path: Optional[str] = None
    # Kokoro mode/model controls (optional)
    kokoro_mode: Optional[str] = None  # local|api|hf
    kokoro_lang: Optional[str] = None  # a,b,e,f,h,i,j,p,z (KPipeline phonemizer)
    kokoro_model_path: Optional[str] = None
    kokoro_api_base_url: Optional[str] = None
    kokoro_api_key: Optional[str] = None
    kokoro_api_model: Optional[str] = None
    # Silero TTS controls (optional)
    silero_speaker: Optional[str] = None
    silero_language: Optional[str] = None
    silero_model_id: Optional[str] = None
    # LLM tuning (optional)
    llm_context: Optional[int] = None
    llm_max_tokens: Optional[int] = None
    enable_filler_audio: Optional[bool] = None
    llm_streaming_tts_overlap: Optional[bool] = None
    # Allow intentional override for incompatible runtime/device combinations.
    force_incompatible_apply: Optional[bool] = False


class SwitchModelResponse(BaseModel):
    """Response from model switch."""
    success: bool
    message: str
    requires_restart: bool = False
    status: Optional[str] = None
    recovery_status: Optional[str] = None
    service_available: Optional[bool] = None
    health_status: Optional[str] = None
    inspection_command: Optional[str] = None
    settings_pending: Optional[bool] = None
    remediation: Optional[str] = None


def _switch_recovery_response(result):
    # The switch wrapper has attempted its own saved env/YAML undo. Its writes
    # may be refused by concurrency guards: do not assert complete disk recovery.
    return SwitchModelResponse(
        success=False, requires_restart=True, status="warning",
        message=result["message"], recovery_status=result["recovery_status"],
        service_available=result.get("service_available"), health_status=result.get("health_status"),
        inspection_command=result.get("inspection_command"), settings_pending=None,
        remediation="AVA attempted to undo this model change in the saved settings. Verify the saved values before restarting. Keep calls paused until the service is ready.",
    )


def _infer_kroko_embedded(backend: str, model_path: Optional[str], kroko_url: Optional[str], explicit: Optional[bool]) -> Optional[bool]:
    """
    Infer whether Kroko should run in embedded mode for hot-switch requests.

    Rationale:
    - In the UI, selecting a Kroko "installed model" implies embedded mode.
    - Historically, the UI did not pass kroko_embedded=true, so hot-switch would
      update KROKO_MODEL_PATH but keep kroko_embedded=false, leading to confusing
      "loaded" status while actually targeting the cloud endpoint (and failing without an API key).
    """
    if backend != "kroko":
        return explicit
    if explicit is not None:
        return bool(explicit)
    if model_path:
        # Installed/embedded Kroko models are mounted under /app/models/kroko (preferred)
        # and sometimes under /app/models/stt (legacy).
        if model_path.startswith("/app/models/kroko/") or model_path.startswith("/app/models/stt/"):
            return True
        # Fallback heuristic: if operator provided a model file path, treat as embedded.
        low = model_path.lower()
        if low.endswith(".onnx") or low.endswith(".data"):
            return True
    if kroko_url and "app.kroko.ai" in kroko_url:
        return False
    return explicit


# Mirrors local_ai_server/constants.py SENSE_VOICE_LANGUAGES (kept in sync by tests).
SENSE_VOICE_LANGUAGES = ("auto", "zh", "en", "ja", "ko", "yue")


def _rollback_env_snapshot(previous_env: Dict[str, str], env_updates: Dict[str, str]) -> Dict[str, Optional[str]]:
    """Preserve both values and absence for every environment key a switch writes."""
    snapshot: Dict[str, Optional[str]] = dict(previous_env)
    for key in env_updates:
        snapshot.setdefault(key, None)
    return snapshot


def _restore_env_file(env_file: str, snapshot: Dict[str, Optional[str]], applied=None) -> None:
    """Restore values and remove overrides introduced by a failed switch."""
    from services.config_actor import current_actor
    from services.env_writes import restore_env_values
    if applied is None:
        upsert_env_vars(env_file, snapshot, summary="Local AI model switch rolled back")
    else:
        restore_env_values(env_file, snapshot, applied, actor=current_actor(), summary="Local AI model switch rolled back")


def _catalog_sherpa_model_type(model_path: Optional[str]) -> Optional[str]:
    """Return the catalog ``model_type`` for a Sherpa model directory, if it is a catalog entry."""
    if not model_path:
        return None
    try:
        from api.models_catalog import SHERPA_STT_MODELS
    except Exception:
        return None
    name = os.path.basename(os.path.normpath(str(model_path)))
    for entry in SHERPA_STT_MODELS:
        if entry.get("model_path") == name and entry.get("model_type"):
            return str(entry["model_type"])
    return None


def _normalize_switch_request(request: SwitchModelRequest) -> SwitchModelRequest:
    backend = (request.backend or "").strip().lower()
    updater = getattr(request, "model_copy", None) or getattr(request, "copy", None)
    if request.model_type == "tts" and backend == "kokoro" and updater:
        from api.models_catalog import KOKORO_LANGUAGE_CODES, KOKORO_TTS_MODELS
        language = request.kokoro_lang
        if language is None and request.voice:
            language = KOKORO_TTS_MODELS[0]["voice_lang_codes"].get(request.voice.strip())
        if language is not None:
            language = language.strip().lower()
            if language not in KOKORO_LANGUAGE_CODES:
                raise HTTPException(status_code=400, detail="Kokoro language must be one of: " + ", ".join(KOKORO_LANGUAGE_CODES))
            request = updater(update={"kokoro_lang": language})
    if request.model_type == "stt" and backend == "sherpa" and updater:
        update: Dict[str, Any] = {}
        if not request.sherpa_model_type:
            # An explicit operator selection always wins; otherwise use the catalog's mode so
            # applying an offline model (e.g. SenseVoice) from an online setup switches modes.
            inferred_type = _catalog_sherpa_model_type(request.sherpa_model_path or request.model_path)
            if inferred_type:
                update["sherpa_model_type"] = inferred_type
        if request.sherpa_sense_voice_language is not None:
            update["sherpa_sense_voice_language"] = request.sherpa_sense_voice_language.strip().lower()
        if update:
            request = updater(update=update)
    if request.model_type == "stt" and backend == "kroko":
        inferred = _infer_kroko_embedded(
            backend=backend,
            model_path=request.model_path,
            kroko_url=request.kroko_url,
            explicit=request.kroko_embedded,
        )
        if inferred is not None and request.kroko_embedded is None:
            updater = getattr(request, "model_copy", None) or getattr(request, "copy", None)
            if updater:
                return updater(update={"kroko_embedded": bool(inferred)})
    return request


def _sherpa_status_matches(request: SwitchModelRequest, stt: Dict[str, Any]) -> bool:
    """Verify a Sherpa switch against local-ai-server status, including SenseVoice settings.

    Language/ITN are checked even when the model path is unchanged. They are only
    enforced when the loaded model reports itself as SenseVoice, since transducers
    ignore them.
    """
    expected_path = request.sherpa_model_path or request.model_path
    if expected_path and stt.get("path") != expected_path:
        return False
    if request.sherpa_model_type and stt.get("sherpa_model_type") not in (None, request.sherpa_model_type):
        return False
    if stt.get("sherpa_model_family") == "sense_voice":
        if (
            request.sherpa_sense_voice_language
            and stt.get("sherpa_sense_voice_language") != request.sherpa_sense_voice_language
        ):
            return False
        if (
            request.sherpa_sense_voice_use_itn is not None
            and stt.get("sherpa_sense_voice_use_itn") is not bool(request.sherpa_sense_voice_use_itn)
        ):
            return False
    return True


def _kokoro_status_matches(request: SwitchModelRequest, kokoro: Dict[str, Any]) -> bool:
    """Verify effective voice/language even when the model path is unchanged."""
    if request.kokoro_mode and (kokoro.get("mode") or "").lower() != request.kokoro_mode.lower():
        return False
    if request.voice and kokoro.get("voice") != request.voice:
        return False
    if request.kokoro_lang and kokoro.get("lang") != request.kokoro_lang:
        return False
    if request.kokoro_api_base_url and kokoro.get("api_base_url") != request.kokoro_api_base_url:
        return False
    expected_model = request.kokoro_model_path or request.model_path
    return not expected_model or kokoro.get("model_path") == expected_model


def _build_local_ai_env_and_yaml_updates(request: SwitchModelRequest) -> tuple[Dict[str, str], Dict[str, Any]]:
    """
    Pure mapping from SwitchModelRequest -> env_updates/yaml_updates.

    Keep this logic side-effect free so we can unit test switch mapping without
    needing Docker/websockets.
    """
    request = _normalize_switch_request(request)
    env_updates: Dict[str, str] = {}
    yaml_updates: Dict[str, Any] = {}

    if request.model_type == "stt":
        if request.backend:
            env_updates["LOCAL_STT_BACKEND"] = request.backend
            yaml_updates["stt_backend"] = request.backend

            if request.backend == "vosk" and request.model_path:
                env_updates["LOCAL_STT_MODEL_PATH"] = request.model_path
                yaml_updates["stt_model"] = request.model_path
            elif request.backend == "kroko":
                effective_embedded = _infer_kroko_embedded(
                    backend="kroko",
                    model_path=request.model_path,
                    kroko_url=request.kroko_url,
                    explicit=request.kroko_embedded,
                )
                if request.language:
                    env_updates["KROKO_LANGUAGE"] = request.language
                    yaml_updates["kroko_language"] = request.language
                if request.kroko_url:
                    env_updates["KROKO_URL"] = request.kroko_url
                # For embedded mode: set KROKO_EMBEDDED=1 and auto-detect model if not provided
                if request.model_path:
                    env_updates["KROKO_MODEL_PATH"] = request.model_path
                    env_updates["KROKO_EMBEDDED"] = "1" if effective_embedded is not False else "0"
                    yaml_updates["kroko_model_path"] = request.model_path
                elif effective_embedded:
                    # Auto-detect Kroko model file when embedded=true but no path specified
                    env_updates["KROKO_EMBEDDED"] = "1"
                    detected_path = _auto_detect_kroko_model()
                    if detected_path:
                        env_updates["KROKO_MODEL_PATH"] = detected_path
                        yaml_updates["kroko_model_path"] = detected_path
                elif effective_embedded is not None:
                    env_updates["KROKO_EMBEDDED"] = "0"  # Cloud mode
                if request.kroko_port is not None:
                    env_updates["KROKO_PORT"] = str(request.kroko_port)
            elif request.backend == "sherpa":
                sherpa_path = request.sherpa_model_path or request.model_path
                if sherpa_path:
                    env_updates["SHERPA_MODEL_PATH"] = sherpa_path
                    yaml_updates["sherpa_model_path"] = sherpa_path
                if request.sherpa_model_type:
                    env_updates["SHERPA_MODEL_TYPE"] = request.sherpa_model_type
                    yaml_updates["sherpa_model_type"] = request.sherpa_model_type
                if request.sherpa_vad_model_path:
                    env_updates["SHERPA_VAD_MODEL_PATH"] = request.sherpa_vad_model_path
                    yaml_updates["sherpa_vad_model_path"] = request.sherpa_vad_model_path
                if request.sherpa_sense_voice_language:
                    env_updates["SHERPA_SENSE_VOICE_LANGUAGE"] = request.sherpa_sense_voice_language
                    yaml_updates["sherpa_sense_voice_language"] = request.sherpa_sense_voice_language
                if request.sherpa_sense_voice_use_itn is not None:
                    env_updates["SHERPA_SENSE_VOICE_USE_ITN"] = "true" if request.sherpa_sense_voice_use_itn else "false"
                    yaml_updates["sherpa_sense_voice_use_itn"] = bool(request.sherpa_sense_voice_use_itn)
            elif request.backend == "whisper_cpp":
                whisper_path = request.whisper_cpp_model_path or request.model_path
                if whisper_path:
                    env_updates["WHISPER_CPP_MODEL_PATH"] = whisper_path
                    yaml_updates["whisper_cpp_model_path"] = whisper_path
                if request.whisper_cpp_language:
                    env_updates["WHISPER_CPP_LANGUAGE"] = request.whisper_cpp_language
                    yaml_updates["whisper_cpp_language"] = request.whisper_cpp_language
            elif request.backend == "tone":
                tone_path = request.tone_model_path or request.model_path
                if tone_path:
                    env_updates["TONE_MODEL_PATH"] = tone_path
                    yaml_updates["tone_model_path"] = tone_path
                if request.tone_decoder_type:
                    env_updates["TONE_DECODER_TYPE"] = request.tone_decoder_type
                    yaml_updates["tone_decoder_type"] = request.tone_decoder_type
                if request.tone_kenlm_path:
                    env_updates["TONE_KENLM_PATH"] = request.tone_kenlm_path
                    yaml_updates["tone_kenlm_path"] = request.tone_kenlm_path
            elif request.backend == "faster_whisper":
                if request.model_path:
                    env_updates["FASTER_WHISPER_MODEL"] = request.model_path
                    yaml_updates["stt_model"] = request.model_path
                if request.faster_whisper_device:
                    env_updates["FASTER_WHISPER_DEVICE"] = request.faster_whisper_device
                if request.faster_whisper_compute_type:
                    env_updates["FASTER_WHISPER_COMPUTE_TYPE"] = request.faster_whisper_compute_type
                if request.faster_whisper_language:
                    env_updates["FASTER_WHISPER_LANGUAGE"] = request.faster_whisper_language
                    yaml_updates["faster_whisper_language"] = request.faster_whisper_language

    elif request.model_type == "tts":
        if request.backend:
            env_updates["LOCAL_TTS_BACKEND"] = request.backend
            yaml_updates["tts_backend"] = request.backend

            if request.backend == "piper" and request.model_path:
                env_updates["LOCAL_TTS_MODEL_PATH"] = request.model_path
                yaml_updates["tts_voice"] = request.model_path
            elif request.backend == "melotts":
                if request.model_path:
                    env_updates["MELOTTS_VOICE"] = request.model_path
                    yaml_updates["tts_voice"] = request.model_path
            elif request.backend == "silero":
                if request.silero_speaker:
                    env_updates["SILERO_SPEAKER"] = request.silero_speaker
                    yaml_updates["silero_speaker"] = request.silero_speaker
                if request.silero_language:
                    env_updates["SILERO_LANGUAGE"] = request.silero_language
                    yaml_updates["silero_language"] = request.silero_language
                if request.silero_model_id:
                    env_updates["SILERO_MODEL_ID"] = request.silero_model_id
                    yaml_updates["silero_model_id"] = request.silero_model_id
                # SILERO_MODEL_PATH is the torch.hub cache directory, not the
                # speaker:model_id path from the dropdown. Only set if explicitly
                # provided as a real filesystem path.
                if request.model_path and request.model_path.startswith("/"):
                    env_updates["SILERO_MODEL_PATH"] = request.model_path
                    yaml_updates["silero_model_path"] = request.model_path
            elif request.backend == "kokoro":
                if request.kokoro_mode:
                    env_updates["KOKORO_MODE"] = request.kokoro_mode
                if request.kokoro_api_base_url:
                    env_updates["KOKORO_API_BASE_URL"] = request.kokoro_api_base_url
                if request.kokoro_api_key:
                    env_updates["KOKORO_API_KEY"] = request.kokoro_api_key
                if request.kokoro_api_model:
                    env_updates["KOKORO_API_MODEL"] = request.kokoro_api_model
                if request.voice:
                    env_updates["KOKORO_VOICE"] = request.voice
                    yaml_updates["kokoro_voice"] = request.voice
                if request.kokoro_lang:
                    env_updates["KOKORO_LANG"] = request.kokoro_lang
                    yaml_updates["kokoro_lang"] = request.kokoro_lang
                # Auto-detect Kokoro model path for local mode if not provided
                kokoro_model_path = request.kokoro_model_path or request.model_path
                if not kokoro_model_path and request.kokoro_mode in ("local", "hf"):
                    kokoro_model_path = _auto_detect_kokoro_model()
                if kokoro_model_path:
                    env_updates["KOKORO_MODEL_PATH"] = kokoro_model_path
                    yaml_updates["kokoro_model_path"] = kokoro_model_path
            elif request.backend == "matcha":
                if request.model_path:
                    env_updates["MATCHA_MODEL_PATH"] = request.model_path
                    yaml_updates["matcha_model_path"] = request.model_path
                    # Auto-detect vocoder in the same directory
                    model_dir = os.path.dirname(request.model_path)
                    for voc_name in ("hifigan_v2.onnx", "vocos.onnx"):
                        voc_path = os.path.join(model_dir, voc_name)
                        if os.path.isfile(voc_path):
                            env_updates["MATCHA_VOCODER_PATH"] = voc_path
                            yaml_updates["matcha_vocoder_path"] = voc_path
                            break
                    else:
                        # Fallback: assume hifigan_v2 (container path)
                        fallback_voc = os.path.join(
                            os.path.dirname(request.model_path), "hifigan_v2.onnx"
                        )
                        env_updates["MATCHA_VOCODER_PATH"] = fallback_voc
                        yaml_updates["matcha_vocoder_path"] = fallback_voc

    elif request.model_type == "llm":
        if request.model_path:
            env_updates["LOCAL_LLM_MODEL_PATH"] = request.model_path
        if request.llm_context is not None:
            env_updates["LOCAL_LLM_CONTEXT"] = str(int(request.llm_context))
        if request.llm_max_tokens is not None:
            env_updates["LOCAL_LLM_MAX_TOKENS"] = str(int(request.llm_max_tokens))
        if request.enable_filler_audio is not None:
            env_updates["LOCAL_ENABLE_FILLER_AUDIO"] = "true" if request.enable_filler_audio else "false"
        if request.llm_streaming_tts_overlap is not None:
            env_updates["LOCAL_LLM_STREAMING_TTS_OVERLAP"] = "true" if request.llm_streaming_tts_overlap else "false"

    return env_updates, yaml_updates


def _build_local_ai_ws_switch_payload(request: SwitchModelRequest) -> Optional[Dict[str, Any]]:
    """
    Pure mapping from SwitchModelRequest -> local-ai-server WS payload.

    Returns None if the request does not map to a WS switch payload.
    """
    request = _normalize_switch_request(request)
    if request.model_type not in ("stt", "tts") or not request.backend:
        return None

    payload: Dict[str, Any] = {"type": "switch_model"}

    if request.model_type == "stt":
        payload["stt_backend"] = request.backend
        if request.backend == "vosk" and request.model_path:
            payload["stt_model_path"] = request.model_path
        if request.backend == "sherpa":
            sherpa_path = request.sherpa_model_path or request.model_path
            if sherpa_path:
                payload["sherpa_model_path"] = sherpa_path
            if request.sherpa_model_type:
                payload["sherpa_model_type"] = request.sherpa_model_type
            if request.sherpa_vad_model_path:
                payload["sherpa_vad_model_path"] = request.sherpa_vad_model_path
            if request.sherpa_sense_voice_language:
                payload["sherpa_sense_voice_language"] = request.sherpa_sense_voice_language
            if request.sherpa_sense_voice_use_itn is not None:
                payload["sherpa_sense_voice_use_itn"] = bool(request.sherpa_sense_voice_use_itn)
        if request.backend == "whisper_cpp":
            whisper_path = request.whisper_cpp_model_path or request.model_path
            if whisper_path:
                payload["stt_model_path"] = whisper_path
            if request.whisper_cpp_language:
                payload["whisper_cpp_language"] = request.whisper_cpp_language
        if request.backend == "tone":
            tone_path = request.tone_model_path or request.model_path
            if tone_path:
                payload["tone_model_path"] = tone_path
            if request.tone_decoder_type:
                payload["tone_decoder_type"] = request.tone_decoder_type
            if request.tone_kenlm_path:
                payload["tone_kenlm_path"] = request.tone_kenlm_path
        if request.backend == "faster_whisper":
            stt_config: Dict[str, Any] = {}
            if request.model_path:
                stt_config["model"] = request.model_path
            if request.faster_whisper_device:
                stt_config["device"] = request.faster_whisper_device
            if request.faster_whisper_compute_type:
                stt_config["compute_type"] = request.faster_whisper_compute_type
            if stt_config:
                payload["stt_config"] = stt_config
            if request.faster_whisper_language:
                payload["faster_whisper_language"] = request.faster_whisper_language
        if request.backend == "kroko":
            effective_embedded = _infer_kroko_embedded(
                backend="kroko",
                model_path=request.model_path,
                kroko_url=request.kroko_url,
                explicit=request.kroko_embedded,
            )
            if request.language:
                payload["kroko_language"] = request.language
            if request.kroko_url:
                payload["kroko_url"] = request.kroko_url
            if request.kroko_port is not None:
                payload["kroko_port"] = request.kroko_port
            if effective_embedded is not None:
                payload["kroko_embedded"] = bool(effective_embedded)
            if request.model_path:
                payload["kroko_model_path"] = request.model_path
        return payload

    payload["tts_backend"] = request.backend
    if request.backend == "piper" and request.model_path:
        payload["tts_model_path"] = request.model_path
    if request.backend == "melotts" and request.model_path:
        payload["tts_config"] = {"voice": request.model_path}
    if request.backend == "silero":
        if request.silero_speaker:
            payload["silero_speaker"] = request.silero_speaker
        if request.silero_language:
            payload["silero_language"] = request.silero_language
        if request.silero_model_id:
            payload["silero_model_id"] = request.silero_model_id
        # Only send silero_model_path if it's a real filesystem path.
        # The dropdown value (e.g. "xenia:v3_1_ru") is NOT a path —
        # sending it would corrupt torch.hub.set_dir().
        if request.model_path and request.model_path.startswith("/"):
            payload["silero_model_path"] = request.model_path
    if request.backend == "kokoro":
        if request.voice:
            payload["kokoro_voice"] = request.voice
        if request.kokoro_lang:
            payload["kokoro_lang"] = request.kokoro_lang
        if request.kokoro_mode:
            payload["kokoro_mode"] = request.kokoro_mode
        kokoro_model_path = request.kokoro_model_path or request.model_path
        if kokoro_model_path:
            payload["kokoro_model_path"] = kokoro_model_path
        if request.kokoro_api_base_url:
            payload["kokoro_api_base_url"] = request.kokoro_api_base_url
        if request.kokoro_api_key:
            payload["kokoro_api_key"] = request.kokoro_api_key
        if request.kokoro_api_model:
            payload["kokoro_api_model"] = request.kokoro_api_model
    if request.backend == "matcha":
        if request.model_path:
            payload["matcha_model_path"] = request.model_path
            # Auto-detect vocoder in the same directory (check existence)
            model_dir = os.path.dirname(request.model_path)
            voc_resolved = None
            for voc_name in ("hifigan_v2.onnx", "vocos.onnx"):
                voc_path = os.path.join(model_dir, voc_name)
                if os.path.isfile(voc_path):
                    voc_resolved = voc_path
                    break
            payload["matcha_vocoder_path"] = voc_resolved or os.path.join(model_dir, "hifigan_v2.onnx")
    return payload


def get_dir_size_mb(path: str) -> float:
    """Get directory size in MB."""
    total = 0
    try:
        for dirpath, dirnames, filenames in os.walk(path):
            for f in filenames:
                fp = os.path.join(dirpath, f)
                if os.path.exists(fp):
                    total += os.path.getsize(fp)
    except Exception:
        pass
    return round(total / (1024 * 1024), 2)


def get_file_size_mb(path: str) -> float:
    """Get file size in MB."""
    try:
        return round(os.path.getsize(path) / (1024 * 1024), 2)
    except Exception:
        return 0


@router.get("/models", response_model=AvailableModels)
async def list_available_models():
    """
    List all available models from the models directory.
    
    Scans:
    - models/stt/ for Vosk, Sherpa, and Kroko models
    - models/tts/ for Piper and Kokoro models
    - models/llm/ for GGUF models
    """
    from settings import PROJECT_ROOT
    
    models_dir = os.path.join(PROJECT_ROOT, "models")
    
    stt_models: Dict[str, List[ModelInfo]] = {
        "vosk": [],
        "sherpa": [],
        "kroko": [],
        "tone": [],
        "faster_whisper": [],
        "whisper_cpp": [],
    }
    tts_models: Dict[str, List[ModelInfo]] = {
        "piper": [],
        "kokoro": [],
        "melotts": [],
        "silero": [],
        "matcha": []
    }
    llm_models: List[ModelInfo] = []
    
    # Scan STT models
    stt_dir = os.path.join(models_dir, "stt")
    if os.path.exists(stt_dir):
        for item in os.listdir(stt_dir):
            item_path = os.path.join(stt_dir, item)
            if os.path.isdir(item_path):
                if item.startswith("vosk-model"):
                    stt_models["vosk"].append(ModelInfo(
                        id=f"vosk_{item}",
                        name=item,
                        path=f"/app/models/stt/{item}",
                        type="stt",
                        backend="vosk",
                        size_mb=get_dir_size_mb(item_path)
                    ))
                elif "sherpa" in item.lower():
                    stt_models["sherpa"].append(ModelInfo(
                        id=f"sherpa_{item}",
                        name=item,
                        path=f"/app/models/stt/{item}",
                        type="stt",
                        backend="sherpa",
                        size_mb=get_dir_size_mb(item_path)
                    ))
                elif item.lower() in {"t-one", "tone"} or item.lower().startswith("t-one"):
                    stt_models["tone"].append(ModelInfo(
                        id=f"tone_{item}",
                        name=f"T-one ({item})",
                        path=f"/app/models/stt/{item}",
                        type="stt",
                        backend="tone",
                        size_mb=get_dir_size_mb(item_path)
                    ))
                elif "kroko" in item.lower():
                    stt_models["kroko"].append(ModelInfo(
                        id="kroko_embedded",
                        name=f"Kroko Embedded ({item})",
                        path=f"/app/models/stt/{item}",
                        type="stt",
                        backend="kroko",
                        size_mb=get_dir_size_mb(item_path)
                    ))
            elif os.path.isfile(item_path):
                lower = item.lower()
                if lower.endswith(".bin") and (lower.startswith("ggml-") or "whisper" in lower):
                    stt_models["whisper_cpp"].append(ModelInfo(
                        id=f"whisper_cpp_{item}",
                        name=f"Whisper.cpp ({item})",
                        path=f"/app/models/stt/{item}",
                        type="stt",
                        backend="whisper_cpp",
                        size_mb=get_file_size_mb(item_path),
                    ))

    # Scan Kroko embedded models (recommended location: models/kroko/*.data or *.onnx)
    kroko_dir = os.path.join(models_dir, "kroko")
    if os.path.exists(kroko_dir):
        for item in os.listdir(kroko_dir):
            item_path = os.path.join(kroko_dir, item)
            # Kroko models can be .data (sherpa-onnx format) or .onnx files
            if os.path.isfile(item_path) and (item.lower().endswith(".onnx") or item.lower().endswith(".data")):
                # Skip .sha256 checksum files
                if item.lower().endswith(".sha256"):
                    continue
                stt_models["kroko"].append(ModelInfo(
                    id=f"kroko_{item}",
                    name=f"Kroko Embedded ({item})",
                    path=f"/app/models/kroko/{item}",
                    type="stt",
                    backend="kroko",
                    size_mb=get_file_size_mb(item_path)
                ))
    
    # Note: Kroko Cloud API is not added here since it's a cloud service, not an installed model
    # It's available through the catalog but shouldn't appear in "installed" models list
    
    # Scan TTS models
    tts_dir = os.path.join(models_dir, "tts")
    if os.path.exists(tts_dir):
        for item in os.listdir(tts_dir):
            item_path = os.path.join(tts_dir, item)
            if item.endswith(".onnx"):
                name = item.replace(".onnx", "")
                tts_models["piper"].append(ModelInfo(
                    id=f"piper_{name}",
                    name=name,
                    path=f"/app/models/tts/{item}",
                    type="tts",
                    backend="piper",
                    size_mb=get_file_size_mb(item_path)
                ))
            elif item == "kokoro" and os.path.isdir(item_path):
                # Get available Kokoro voices
                voices_dir = os.path.join(item_path, "voices")
                voice_files = {}
                if os.path.exists(voices_dir):
                    for voice in os.listdir(voices_dir):
                        if voice.endswith(".pt"):
                            voice_name = voice.replace(".pt", "")
                            voice_files[voice_name] = voice

                from api.models_catalog import KOKORO_LANGUAGE_CODES
                tts_models["kokoro"].append(ModelInfo(
                    id="kokoro_82m",
                    name="Kokoro v1.0 (82M)",
                    path="/app/models/tts/kokoro",
                    type="tts",
                    backend="kokoro",
                    size_mb=get_dir_size_mb(item_path),
                    voice_files=voice_files,
                    voice_languages={voice: KOKORO_LANGUAGE_CODES[voice[0]] for voice in voice_files if voice and voice[0] in KOKORO_LANGUAGE_CODES},
                    voice_lang_codes={voice: voice[0] for voice in voice_files if voice and voice[0] in KOKORO_LANGUAGE_CODES},
                ))

    # Silero models are virtual (auto-downloaded via torch.hub at runtime),
    # so populate from catalog instead of filesystem scanning.
    # Path format: "<speaker>:<model_id>" — no "silero:" prefix since
    # the dropdown value is already "silero:<path>" via parseSelection().
    from api.models_catalog import SILERO_TTS_MODELS
    for entry in SILERO_TTS_MODELS:
        tts_models["silero"].append(ModelInfo(
            id=entry["id"],
            name=entry["name"],
            path=f"{entry['speaker']}:{entry.get('silero_model_id', 'v3_1_ru')}",
            type="tts",
            backend="silero",
            size_mb=entry.get("size_mb", 100),
        ))
    
    # Scan Matcha TTS models (directories matching matcha-icefall-*)
    if os.path.exists(tts_dir):
        for item in os.listdir(tts_dir):
            item_path = os.path.join(tts_dir, item)
            if os.path.isdir(item_path) and item.startswith("matcha-icefall-"):
                # Find the acoustic model ONNX file
                model_onnx = None
                for f in os.listdir(item_path):
                    if f.endswith(".onnx") and "model" in f.lower():
                        model_onnx = f
                        break
                if model_onnx:
                    from api.models_catalog import MATCHA_TTS_MODELS
                    catalog_match = next((m for m in MATCHA_TTS_MODELS if m.get("path", "").endswith(item)), None)
                    display_name = catalog_match["name"] if catalog_match else f"Matcha ({item})"
                    tts_models["matcha"].append(ModelInfo(
                        id=f"matcha_{item}",
                        name=display_name,
                        path=f"/app/models/tts/{item}/{model_onnx}",
                        type="tts",
                        backend="matcha",
                        size_mb=get_dir_size_mb(item_path)
                    ))

    # Scan LLM models — enrich with chat_format from catalog
    from api.models_catalog import LLM_MODELS as _LLM_CATALOG
    _catalog_by_path = {m.get("model_path", ""): m for m in _LLM_CATALOG if m.get("model_path")}
    llm_dir = os.path.join(models_dir, "llm")
    if os.path.exists(llm_dir):
        for item in os.listdir(llm_dir):
            if item.endswith(".gguf"):
                item_path = os.path.join(llm_dir, item)
                catalog_entry = _catalog_by_path.get(item, {})
                llm_models.append(ModelInfo(
                    id=item.replace(".gguf", ""),
                    name=item.replace(".gguf", ""),
                    path=f"/app/models/llm/{item}",
                    type="llm",
                    size_mb=get_file_size_mb(item_path),
                    chat_format=catalog_entry.get("chat_format") or None
                ))
    
    return AvailableModels(
        stt=stt_models,
        tts=tts_models,
        llm=llm_models
    )


@router.get("/capabilities")
async def get_backend_capabilities():
    """
    Get available backend capabilities from the local-ai-server container.
    
    Checks what backends are actually installed/available:
    - Vosk: Always available (pure Python)
    - Sherpa: Check if sherpa-onnx is installed
    - Kroko Embedded: Check if /usr/local/bin/kroko-server exists
    - Kroko Cloud: Always available (requires API key)
    - Piper: Check if piper-tts is installed
    - Kokoro: Check if kokoro models exist
    - LLM: Check if llama-cpp-python is installed
    """
    from settings import get_setting
    import subprocess
    
    capabilities = {
        "stt": {
            "vosk": {"available": False, "reason": ""},
            "sherpa": {"available": False, "reason": ""},
            "kroko_embedded": {"available": False, "reason": ""},
            "kroko_cloud": {"available": True, "reason": "Cloud API (requires KROKO_API_KEY)"},
            "tone": {"available": False, "reason": ""},
            "faster_whisper": {"available": False, "reason": ""},
            "whisper_cpp": {"available": False, "reason": ""},
        },
        "tts": {
            "piper": {"available": False, "reason": ""},
            "kokoro": {"available": False, "reason": ""},
            "melotts": {"available": False, "reason": ""},
            "silero": {"available": False, "reason": ""}
        },
        "llm": {"available": False, "reason": ""}
    }
    
    # Query local-ai-server for its capabilities
    ws_url = get_setting("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
    
    try:
        async with websockets.connect(ws_url, open_timeout=5, proxy=None) as ws:
            auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", os.getenv("LOCAL_WS_AUTH_TOKEN", "")) or "").strip()
            if auth_token:
                await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                data = json.loads(raw)
                if data.get("type") != "auth_response" or data.get("status") != "ok":
                    raise RuntimeError(f"Local AI auth failed: {data}")

            # Request capabilities from local-ai-server
            await ws.send(json.dumps({"type": "capabilities"}))
            response = await asyncio.wait_for(ws.recv(), timeout=5)
            data = json.loads(response)
            
            if data.get("type") == "capabilities_response":
                # Merge capabilities from server
                server_caps = data.get("capabilities", {})
                
                # STT backends
                if server_caps.get("vosk"):
                    capabilities["stt"]["vosk"] = {"available": True, "reason": "Vosk installed"}
                if server_caps.get("sherpa"):
                    capabilities["stt"]["sherpa"] = {"available": True, "reason": "Sherpa-ONNX installed"}
                if server_caps.get("kroko_embedded"):
                    capabilities["stt"]["kroko_embedded"] = {"available": True, "reason": "Kroko binary installed"}
                else:
                    capabilities["stt"]["kroko_embedded"]["reason"] = "Rebuild with INCLUDE_KROKO_EMBEDDED=true"
                if server_caps.get("tone"):
                    capabilities["stt"]["tone"] = {"available": True, "reason": "T-one installed"}
                else:
                    capabilities["stt"]["tone"]["reason"] = "Rebuild with INCLUDE_TONE=true"
                if server_caps.get("faster_whisper"):
                    capabilities["stt"]["faster_whisper"] = {"available": True, "reason": "Faster-Whisper installed"}
                else:
                    capabilities["stt"]["faster_whisper"]["reason"] = "Rebuild with INCLUDE_FASTER_WHISPER=true"
                if server_caps.get("whisper_cpp"):
                    capabilities["stt"]["whisper_cpp"] = {"available": True, "reason": "Whisper.cpp installed"}
                else:
                    capabilities["stt"]["whisper_cpp"]["reason"] = "Rebuild with INCLUDE_WHISPER_CPP=true"

                # TTS backends
                if server_caps.get("piper"):
                    capabilities["tts"]["piper"] = {"available": True, "reason": "Piper TTS installed"}
                if server_caps.get("kokoro"):
                    capabilities["tts"]["kokoro"] = {"available": True, "reason": "Kokoro installed"}
                if server_caps.get("melotts"):
                    capabilities["tts"]["melotts"] = {"available": True, "reason": "MeloTTS installed"}
                else:
                    capabilities["tts"]["melotts"]["reason"] = "Rebuild with INCLUDE_MELOTTS=true"
                if server_caps.get("silero"):
                    capabilities["tts"]["silero"] = {"available": True, "reason": "Silero TTS installed"}
                else:
                    capabilities["tts"]["silero"]["reason"] = "Rebuild with INCLUDE_SILERO=true"

                # LLM
                if server_caps.get("llama"):
                    capabilities["llm"] = {"available": True, "reason": "llama-cpp-python installed"}
            else:
                # Fallback: assume basic capabilities based on what we can detect
                capabilities["stt"]["vosk"] = {"available": True, "reason": "Default backend"}
                capabilities["tts"]["piper"] = {"available": True, "reason": "Default backend"}
                # Only claim LLM available if GPU is present or user forced full mode;
                # CPU-only defaults to runtime_mode=minimal which skips LLM preload.
                _gpu = os.getenv("GPU_AVAILABLE", "false").strip().lower() in ("1", "true", "yes")
                _forced_full = (os.getenv("LOCAL_AI_MODE") or "").strip().lower() == "full"
                if _gpu or _forced_full:
                    capabilities["llm"] = {"available": True, "reason": "Default backend"}
                else:
                    capabilities["llm"] = {"available": False, "reason": "CPU minimal mode — LLM not preloaded. Set LOCAL_AI_MODE=full or add GPU."}
                
    except Exception as e:
        # Server not reachable - return minimal capabilities
        capabilities["stt"]["vosk"] = {"available": True, "reason": "Default backend"}
        capabilities["tts"]["piper"] = {"available": True, "reason": "Default backend"}
        # Same GPU/mode check as above — don't mislead the UI about LLM on CPU minimal.
        _gpu = os.getenv("GPU_AVAILABLE", "false").strip().lower() in ("1", "true", "yes")
        _forced_full = (os.getenv("LOCAL_AI_MODE") or "").strip().lower() == "full"
        if _gpu or _forced_full:
            capabilities["llm"] = {"available": True, "reason": "Default backend"}
        else:
            capabilities["llm"] = {"available": False, "reason": "CPU minimal mode — LLM not preloaded. Set LOCAL_AI_MODE=full or add GPU."}
        capabilities["error"] = str(e)
    
    return capabilities


@router.get("/status")
async def get_local_ai_status():
    """
    Get current status from local-ai-server including active backends and models.
    """
    from settings import get_setting
    
    ws_url = get_setting("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
    
    try:
        async with websockets.connect(ws_url, open_timeout=5, proxy=None) as ws:
            auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", os.getenv("LOCAL_WS_AUTH_TOKEN", "")) or "").strip()
            if auth_token:
                await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                data = json.loads(raw)
                if data.get("type") != "auth_response" or data.get("status") != "ok":
                    raise RuntimeError(f"Local AI auth failed: {data}")

            await ws.send(json.dumps({"type": "status"}))
            response = await asyncio.wait_for(ws.recv(), timeout=5)
            data = json.loads(response)
            return {
                "connected": True,
                "status": data.get("status", "unknown"),
                "stt_backend": data.get("stt_backend"),
                "tts_backend": data.get("tts_backend"),
                "models": data.get("models", {})
            }
    except Exception as e:
        return {
            "connected": False,
            "error": str(e)
        }


@router.post("/switch", response_model=SwitchModelResponse)
async def switch_model(request: SwitchModelRequest):
    """Apply one verified switch, rejecting overlap across snapshot through rollback."""
    if _model_switch_lock.locked():
        raise HTTPException(status_code=409, detail="A Local AI model switch is already in progress. Retry after it completes.")
    async with _model_switch_lock:
        return await _switch_model(request)


async def _switch_model(request: SwitchModelRequest):
    """
    Switch the active model on local-ai-server with rollback support.
    
    For STT/TTS backend changes, updates environment variables AND YAML config,
    then triggers a container restart to reload the model. If the new model
    fails to load, automatically rolls back to the previous configuration.
    """
    from settings import PROJECT_ROOT, get_setting, CONFIG_PATH
    from api.config import update_yaml_provider_field
    from api.system import _recreate_via_compose, _check_active_calls

    # Guard: warn if there are active calls (model switch can disrupt in-flight audio)
    if not request.force_incompatible_apply:
        try:
            call_status = await _check_active_calls()
            if not call_status.get("reachable", False):
                return SwitchModelResponse(
                    success=False,
                    message=(
                        "Cannot switch model: unable to verify active calls (AI Engine sessions API unreachable). "
                        "Ensure ai_engine is running, or set force_incompatible_apply=true to override."
                    ),
                    requires_restart=False,
                )
            if call_status.get("active_calls", 0) > 0:
                return SwitchModelResponse(
                    success=False,
                    message=(
                        f"Cannot switch model: {call_status['active_calls']} active call(s) in progress. "
                        "Wait for calls to complete or set force_incompatible_apply=true to override."
                    ),
                    requires_restart=False,
                )
        except Exception:
            return SwitchModelResponse(
                success=False,
                message=(
                    "Cannot switch model: unable to verify active calls (internal error). "
                    "Ensure ai_engine is running, or set force_incompatible_apply=true to override."
                ),
                requires_restart=False,
            )

    request = _normalize_switch_request(request)
    if request.sherpa_sense_voice_language and request.sherpa_sense_voice_language not in SENSE_VOICE_LANGUAGES:
        return SwitchModelResponse(
            success=False,
            message=(
                f"Unsupported SenseVoice language '{request.sherpa_sense_voice_language}'. "
                f"Use one of: {', '.join(SENSE_VOICE_LANGUAGES)}."
            ),
            requires_restart=False,
        )
    env_file = os.path.join(PROJECT_ROOT, ".env")
    env_updates: Dict[str, str] = {}
    yaml_updates: Dict[str, Any] = {}  # Track YAML updates for sync
    requires_restart = False

    async def _try_ws_switch(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Try to hot-switch via local-ai-server websocket. Returns response dict on success, None on failure."""
        ws_url = get_setting("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
        try:
            async with websockets.connect(ws_url, open_timeout=5, proxy=None) as ws:
                auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", os.getenv("LOCAL_WS_AUTH_TOKEN", "")) or "").strip()
                if auth_token:
                    await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                    auth_data = json.loads(raw)
                    if auth_data.get("type") != "auth_response" or auth_data.get("status") != "ok":
                        raise RuntimeError(f"Local AI auth failed: {auth_data}")

                await ws.send(json.dumps(payload))
                raw = await asyncio.wait_for(ws.recv(), timeout=60)
                data = json.loads(raw)
                return data
        except Exception:
            return None

    async def _fetch_status() -> Optional[Dict[str, Any]]:
        ws_url = get_setting("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
        async with websockets.connect(ws_url, open_timeout=5, proxy=None) as ws:
            auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", os.getenv("LOCAL_WS_AUTH_TOKEN", "")) or "").strip()
            if auth_token:
                await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                auth_data = json.loads(raw)
                if auth_data.get("type") != "auth_response" or auth_data.get("status") != "ok":
                    raise RuntimeError(f"Local AI auth failed: {auth_data}")

            await ws.send(json.dumps({"type": "status"}))
            raw = await asyncio.wait_for(ws.recv(), timeout=5)
            data = json.loads(raw)
            if data.get("type") != "status_response":
                return None
            return data

    def _status_matches(data: Dict[str, Any]) -> bool:
        if data.get("type") != "status_response" or data.get("status") != "ok":
            return False

        models = data.get("models") or {}
        stt = models.get("stt") or {}
        llm = models.get("llm") or {}
        tts = models.get("tts") or {}
        kroko = data.get("kroko") or {}
        kokoro = data.get("kokoro") or {}

        if request.model_type == "llm":
            if request.model_path and not (bool(llm.get("loaded")) and llm.get("path") == request.model_path):
                return False
            cfg = llm.get("config") or {}
            server_cfg = data.get("config") or {}
            if request.llm_context is not None and int(cfg.get("context") or 0) != int(request.llm_context):
                return False
            if request.llm_max_tokens is not None and int(cfg.get("max_tokens") or 0) != int(request.llm_max_tokens):
                return False
            if request.enable_filler_audio is not None and bool(server_cfg.get("enable_filler_audio")) != bool(request.enable_filler_audio):
                return False
            if request.llm_streaming_tts_overlap is not None and bool(server_cfg.get("llm_streaming_tts_overlap")) != bool(request.llm_streaming_tts_overlap):
                return False
            return True

        if request.model_type == "stt":
            if request.backend and data.get("stt_backend") != request.backend:
                return False
            if not bool(stt.get("loaded")):
                return False
            if request.backend == "vosk" and request.model_path:
                return stt.get("path") == request.model_path
            if request.backend == "sherpa":
                return _sherpa_status_matches(request, stt)
            if request.backend == "faster_whisper":
                # Device/compute_type are intentionally NOT strict-checked here:
                # local_ai_server applies a CUDA→CPU fallback at model-load time
                # (see server.py: faster_whisper_device/compute reset on init
                # failure). Strict matching would trigger an admin rollback of a
                # working server. The env file persists the requested values for
                # the next restart, and the status panel surfaces actual runtime
                # device/compute_type for the operator.
                if request.model_path and stt.get("path") != request.model_path:
                    return False
                return True
            if request.backend == "whisper_cpp":
                expected = request.whisper_cpp_model_path or request.model_path
                return (not expected) or stt.get("path") == expected
            if request.backend == "tone":
                expected = request.tone_model_path or request.model_path
                return (not expected) or stt.get("path") == expected
            if request.backend == "kroko":
                if request.kroko_embedded is not None and bool(kroko.get("embedded")) != bool(request.kroko_embedded):
                    return False
                if request.kroko_port is not None and kroko.get("port") != request.kroko_port:
                    return False
                if request.kroko_url and kroko.get("url") != request.kroko_url:
                    return False
                if request.language and kroko.get("language") != request.language:
                    return False
                if request.model_path and kroko.get("model_path") != request.model_path:
                    return False
                return True
            return True

        if request.model_type == "tts":
            if request.backend and data.get("tts_backend") != request.backend:
                return False
            if not bool(tts.get("loaded")):
                return False
            if request.backend == "piper" and request.model_path:
                return tts.get("path") == request.model_path
            if request.backend == "melotts" and request.model_path:
                return tts.get("path") == request.model_path
            if request.backend == "silero":
                silero = data.get("silero") or {}
                if request.silero_speaker and silero.get("speaker") != request.silero_speaker:
                    return False
                if request.silero_language and silero.get("language") != request.silero_language:
                    return False
                if request.silero_model_id and silero.get("model_id") != request.silero_model_id:
                    return False
                return True
            if request.backend == "kokoro":
                return _kokoro_status_matches(request, kokoro)
            return True

        return True

    async def _wait_for_status(timeout_sec: float = 30.0) -> Optional[Dict[str, Any]]:
        deadline = time.time() + timeout_sec
        last_error: Optional[str] = None
        while time.time() < deadline:
            try:
                data = await _fetch_status()
                if data and _status_matches(data):
                    return data
            except Exception as e:
                last_error = str(e)
            await asyncio.sleep(1.0)
        return None

    def _read_yaml_provider_fields(provider_name: str, fields: List[str]) -> Dict[str, Any]:
        # Read merged config (base + local override) so we see operator changes too.
        try:
            from api.config import _read_merged_config_dict
            cfg = _read_merged_config_dict()
        except Exception:
            # Fallback to reading base file directly if import fails.
            if not os.path.exists(CONFIG_PATH):
                return {f: None for f in fields}
            try:
                with open(CONFIG_PATH, "r") as f:
                    cfg = yaml.safe_load(f) or {}
            except Exception:
                return {f: None for f in fields}
        prov = (cfg.get("providers") or {}).get(provider_name) or {}
        if not isinstance(prov, dict):
            prov = {}
        result: Dict[str, Any] = {}
        for field in fields:
            result[field] = prov.get(field)
        return result
    
    # 1. Save current config for potential rollback
    previous_env = _read_env_values(env_file, [
        "LOCAL_STT_BACKEND", "LOCAL_STT_MODEL_PATH", "SHERPA_MODEL_PATH", "WHISPER_CPP_MODEL_PATH",
        "KROKO_LANGUAGE", "KROKO_EMBEDDED", "KROKO_PORT", "KROKO_URL", "KROKO_MODEL_PATH",
        "LOCAL_TTS_BACKEND", "LOCAL_TTS_MODEL_PATH",
        "SILERO_SPEAKER", "SILERO_LANGUAGE", "SILERO_MODEL_ID", "SILERO_SAMPLE_RATE", "SILERO_MODEL_PATH",
        "KOKORO_MODE", "KOKORO_VOICE", "KOKORO_LANG", "KOKORO_MODEL_PATH",
        "KOKORO_API_BASE_URL", "KOKORO_API_KEY", "KOKORO_API_MODEL",
        "MATCHA_MODEL_PATH", "MATCHA_VOCODER_PATH",
        "MELOTTS_VOICE", "MELOTTS_DEVICE", "FASTER_WHISPER_MODEL", "FASTER_WHISPER_DEVICE",
        "TONE_MODEL_PATH", "TONE_DECODER_TYPE", "TONE_KENLM_PATH",
        "SHERPA_MODEL_TYPE", "SHERPA_VAD_MODEL_PATH",
        "SHERPA_SENSE_VOICE_LANGUAGE", "SHERPA_SENSE_VOICE_USE_ITN",
        "FASTER_WHISPER_COMPUTE_TYPE", "FASTER_WHISPER_LANGUAGE", "WHISPER_CPP_LANGUAGE",
        "LOCAL_LLM_MODEL_PATH", "LOCAL_LLM_CONTEXT", "LOCAL_LLM_MAX_TOKENS",
        "LOCAL_ENABLE_FILLER_AUDIO", "LOCAL_LLM_STREAMING_TTS_OVERLAP", "GPU_AVAILABLE"
    ])

    # Guard CUDA-only backend selection when runtime GPU is unavailable.
    # Default behavior blocks the switch unless explicitly forced by user intent.
    target_backend = (request.backend or "").strip().lower()
    is_fw_cuda_selection = (
        request.model_type == "stt"
        and target_backend == "faster_whisper"
        and (request.faster_whisper_device or previous_env.get("FASTER_WHISPER_DEVICE", "cpu") or "cpu").strip().lower() == "cuda"
    )
    is_melotts_cuda_selection = (
        request.model_type == "tts"
        and target_backend == "melotts"
        and (previous_env.get("MELOTTS_DEVICE", "cpu") or "cpu").strip().lower() == "cuda"
    )

    if is_fw_cuda_selection or is_melotts_cuda_selection:
        runtime_status: Optional[Dict[str, Any]] = None
        runtime_fetch_error: Optional[str] = None
        try:
            runtime_status = await _fetch_status()
        except Exception as exc:
            runtime_fetch_error = str(exc)

        gpu = (runtime_status or {}).get("gpu") or {}
        runtime_usable = bool(gpu.get("runtime_usable") is True)
        host_detected = gpu.get("host_preflight_detected")
        runtime_reason = _map_cuda_runtime_issue(gpu.get("error") or runtime_fetch_error)

        if not runtime_usable and not bool(request.force_incompatible_apply):
            backend_name = "Faster-Whisper" if is_fw_cuda_selection else "MeloTTS"
            env_key = "FASTER_WHISPER_DEVICE" if is_fw_cuda_selection else "MELOTTS_DEVICE"
            host_hint = (
                "Host preflight reports GPU_AVAILABLE=false. "
                if host_detected is False or (host_detected is None and not _truthy(previous_env.get("GPU_AVAILABLE")))
                else ""
            )
            return SwitchModelResponse(
                success=False,
                requires_restart=False,
                message=(
                    f"Blocked {backend_name} CUDA switch: runtime GPU is unavailable ({runtime_reason}). "
                    f"{host_hint}Set `{env_key}=cpu` in Env page, or force apply this incompatible change."
                ).strip(),
            )
    
    env_updates, yaml_updates = _build_local_ai_env_and_yaml_updates(request)
    previous_env = _rollback_env_snapshot(previous_env, env_updates)

    if request.model_type in ("stt", "tts") and request.backend:
        # Prefer hot switching via WS; fallback to recreate if needed.
        requires_restart = False

    elif request.model_type == "llm":
        wants_llm_change = (
            bool(request.model_path)
            or request.llm_context is not None
            or request.llm_max_tokens is not None
            or request.enable_filler_audio is not None
            or request.llm_streaming_tts_overlap is not None
        )
        if wants_llm_change:
            # Tuning-only change (no model_path) in minimal runtime mode has no
            # effect: minimal mode runs with llm_model=None, so context/max_tokens/
            # filler tweaks land on a server that never loaded an LLM. The verify
            # path only checks llm.loaded when model_path is set, so without this
            # guard a tuning-only switch would falsely report success. Fail loudly.
            if not request.model_path:
                try:
                    pre_status = await _fetch_status()
                except Exception:
                    pre_status = None
                pre_runtime_mode = (
                    ((pre_status or {}).get("config") or {}).get("runtime_mode") or ""
                ).strip().lower()
                pre_llm_backend = (
                    (((pre_status or {}).get("models") or {}).get("llm") or {}).get("backend") or ""
                )
                # A remote LLM serves minimal mode too, so its tuning does apply.
                if pre_runtime_mode == "minimal" and pre_llm_backend != "openai_compatible":
                    return SwitchModelResponse(
                        success=False,
                        requires_restart=False,
                        message=(
                            "Cannot apply LLM tuning: local-ai-server is in minimal runtime "
                            "mode (no LLM loaded), so context/max-tokens/filler changes have "
                            "no effect. Set LOCAL_AI_MODE=full (and provide an LLM model) or "
                            "add a GPU to enable LLM tuning."
                        ),
                    )
            # LLM flow supports best-effort hot switch + verification before falling back to recreate.
            payload: Dict[str, Any] = {"type": "switch_model"}
            if request.model_path:
                payload["llm_model_path"] = request.model_path
            llm_cfg: Dict[str, Any] = {}
            if request.llm_context is not None:
                llm_cfg["context"] = int(request.llm_context)
            if request.llm_max_tokens is not None:
                llm_cfg["max_tokens"] = int(request.llm_max_tokens)
            # Resolve chat_format from catalog so hot-reload uses the correct template.
            if request.model_path:
                from api.models_catalog import LLM_MODELS as _LLM_CATALOG
                _cat_by_path = {m.get("model_path", ""): m for m in _LLM_CATALOG if m.get("model_path")}
                model_basename = os.path.basename(request.model_path)
                cat_entry = _cat_by_path.get(model_basename, {})
                catalog_chat_format = (cat_entry.get("chat_format") or "").strip()
                if catalog_chat_format:
                    llm_cfg["chat_format"] = catalog_chat_format
            if llm_cfg:
                payload["llm_config"] = llm_cfg
            runtime_cfg: Dict[str, Any] = {}
            if request.enable_filler_audio is not None:
                runtime_cfg["enable_filler_audio"] = bool(request.enable_filler_audio)
            if request.llm_streaming_tts_overlap is not None:
                runtime_cfg["llm_streaming_tts_overlap"] = bool(request.llm_streaming_tts_overlap)
            if runtime_cfg:
                payload["runtime_config"] = runtime_cfg

            ws_resp = await _try_ws_switch(payload)
            if (
                ws_resp
                and ws_resp.get("type") == "switch_response"
                and ws_resp.get("status") in {"success", "no_change"}
            ):
                previous_env = await run_actor_io(_update_env_file, env_file, env_updates) or previous_env
                verified = await _wait_for_status(timeout_sec=45.0)
                if verified:
                    return SwitchModelResponse(
                        success=True,
                        message="LLM settings applied via hot-switch",
                        requires_restart=False,
                    )
                # Rollback on verification failure (enforce by recreate)
                try:
                    await run_actor_io(_restore_env_file, env_file, previous_env, env_updates)
                except Exception:
                    pass
                try:
                    restart = await _recreate_via_compose("local_ai_server")
                    if restart.get("status") == "warning" and restart.get("recovery_status") in {"recovered", "failed", "not_needed", "unavailable"}:
                        return _switch_recovery_response(restart)
                except Exception:
                    pass
                return SwitchModelResponse(
                    success=False,
                    message="LLM switch did not verify as loaded within 45s; rolled back to previous configuration.",
                    requires_restart=True,
                )
            requires_restart = True
    
    # Snapshot previous YAML fields for rollback (only for fields we will touch).
    previous_yaml = _read_yaml_provider_fields("local", list(yaml_updates.keys())) if yaml_updates else {}

    # 2. Try hot-switch for STT/TTS via WS before falling back to recreate.
    if request.model_type in ("stt", "tts") and request.backend:
        payload = _build_local_ai_ws_switch_payload(request)
        ws_resp = await _try_ws_switch(payload or {"type": "switch_model"})
        if (
            ws_resp
            and ws_resp.get("type") == "switch_response"
            and ws_resp.get("status") in {"success", "no_change"}
        ):
            requires_restart = False
        else:
            requires_restart = True

    # 3. Update .env file AND YAML config (always persist intent)
    if env_updates:
        previous_env = await run_actor_io(_update_env_file, env_file, env_updates) or previous_env
    
    # Sync to YAML config for consistency
    if yaml_updates:
        for field, value in yaml_updates.items():
            await run_actor_io(
                update_yaml_provider_field,
                "local",
                field,
                value,
            )
    
    # 4. Recreate container if needed (restart doesn't reload .env)
    if requires_restart:
        restart = None
        try:
            restart = await _recreate_via_compose("local_ai_server")
            if restart.get("status") == "warning" and restart.get("recovery_status") in {"recovered", "failed", "not_needed", "unavailable"}:
                raise RuntimeError("The new service did not become ready.")
        except Exception as e:
            # Attempt rollback on any error (env + YAML)
            try:
                await run_actor_io(_restore_env_file, env_file, previous_env, env_updates)
            except Exception:
                pass
            if previous_yaml:
                for field, value in previous_yaml.items():
                    try:
                        await run_actor_io(
                            update_yaml_provider_field,
                            "local",
                            field,
                            value,
                        )
                    except Exception:
                        pass
            if isinstance(restart, dict) and restart.get("status") == "warning" and restart.get("recovery_status"):
                return _switch_recovery_response(restart)
            return SwitchModelResponse(
                success=False, message=f"Failed to recreate container: {str(e)}. Attempted rollback.",
                requires_restart=True,
            )

    # 5. Verify the new model loads; rollback if it doesn't.
    verified = await _wait_for_status(timeout_sec=30.0)
    if verified:
        return SwitchModelResponse(
            success=True,
            message="Model switch verified as loaded",
            requires_restart=requires_restart,
        )

    # Rollback env + YAML, and enforce rollback by recreating container.
    try:
        await run_actor_io(_restore_env_file, env_file, previous_env, env_updates)
    except Exception:
        pass
    if previous_yaml:
        for field, value in previous_yaml.items():
            try:
                await run_actor_io(
                    update_yaml_provider_field,
                    "local",
                    field,
                    value,
                )
            except Exception:
                pass
    try:
        restart = await _recreate_via_compose("local_ai_server")
        if restart.get("status") == "warning" and restart.get("recovery_status") in {"recovered", "failed", "not_needed", "unavailable"}:
            return _switch_recovery_response(restart)
    except Exception:
        pass

    return SwitchModelResponse(
        success=False,
        message="Model switch did not verify as loaded within 30s; rolled back to previous configuration.",
        requires_restart=True,
    )


class DeleteModelRequest(BaseModel):
    model_path: str
    type: str  # stt, tts, llm


@router.delete("/models")
async def delete_model(request: DeleteModelRequest):
    """
    Delete an installed model from the filesystem.
    """
    import shutil
    from settings import PROJECT_ROOT
    
    model_path = request.model_path
    model_type = request.type
    
    # Handle path mapping: local_ai_server returns /app/models/...
    # but admin_ui has models at /app/project/models/...
    if model_path.startswith('/app/models/'):
        model_path = model_path.replace('/app/models/', f'{PROJECT_ROOT}/models/')
    
    # Security: Ensure path is within the models directory
    models_base = os.path.join(PROJECT_ROOT, "models")
    
    # Normalize paths for comparison
    abs_model_path = os.path.abspath(model_path)
    abs_models_base = os.path.abspath(models_base)
    
    if not abs_model_path.startswith(abs_models_base):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid model path: must be within {models_base}"
        )
    
    if not os.path.exists(abs_model_path):
        raise HTTPException(
            status_code=404,
            detail=f"Model not found: {model_path}"
        )
    
    try:
        if os.path.isdir(abs_model_path):
            shutil.rmtree(abs_model_path)
        else:
            os.remove(abs_model_path)
            # Also remove .json config file if exists (for Piper models)
            json_path = abs_model_path.replace('.onnx', '.onnx.json')
            if os.path.exists(json_path):
                os.remove(json_path)
        
        return {
            "success": True,
            "message": f"Model deleted: {os.path.basename(abs_model_path)}"
        }
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail="Permission denied: cannot delete model"
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete model: {str(e)}"
        )



def _read_env_values(env_file: str, keys: list) -> Dict[str, str]:
    from dotenv import dotenv_values

    values = dotenv_values(env_file, interpolate=False)
    return {key: values[key] for key in keys if key in values and values[key] is not None}


def _update_env_file(env_file: str, updates: Dict[str, str]):
    """Persist a model change and capture the exact settings it replaced."""
    from services.config_state import read_file
    from services.config_writers import configuration_lock
    from services.env_writes import snapshot_env_bindings
    with configuration_lock:
        previous = snapshot_env_bindings(read_file(env_file).decode(), updates)
        upsert_env_vars(env_file, updates, header="Local AI model management")
        return previous


# Import docker at module level for switch endpoint
try:
    import docker
except ImportError:
    docker = None


class RebuildRequest(BaseModel):
    """Request to rebuild local-ai-server with specific backends."""
    include_faster_whisper: bool = False
    include_whisper_cpp: bool = False
    include_melotts: bool = False
    include_kroko_embedded: bool = False
    include_tone: bool = False
    include_silero: Optional[bool] = None
    # STT/TTS config to apply after rebuild
    stt_backend: Optional[str] = None
    stt_model: Optional[str] = None
    tts_backend: Optional[str] = None
    tts_voice: Optional[str] = None
    silero_speaker: Optional[str] = None
    silero_language: Optional[str] = None
    silero_model_id: Optional[str] = None


class RebuildResponse(BaseModel):
    """Response from rebuild operation."""
    success: bool
    message: str
    phase: str  # building, restarting, complete, error
    status: Optional[str] = None
    recovery_status: Optional[str] = None
    service_available: Optional[bool] = None
    host_command: Optional[str] = None
    health_status: Optional[str] = None
    inspection_command: Optional[str] = None
    settings_pending: Optional[bool] = None
    remediation: Optional[str] = None


@router.post("/rebuild", response_model=RebuildResponse)
async def rebuild_local_ai_server(request: RebuildRequest):
    """
    Rebuild local-ai-server Docker image with specific build args.
    
    This enables backends like Faster-Whisper and MeloTTS that require
    packages to be installed at build time.
    
    WARNING: This operation takes 5-10 minutes!
    """
    from settings import PROJECT_ROOT
    
    # Build the docker compose build command with build args
    build_args = []
    if request.include_faster_whisper:
        build_args.append("--build-arg")
        build_args.append("INCLUDE_FASTER_WHISPER=true")
    if request.include_whisper_cpp:
        build_args.append("--build-arg")
        build_args.append("INCLUDE_WHISPER_CPP=true")
    if request.include_melotts:
        build_args.append("--build-arg")
        build_args.append("INCLUDE_MELOTTS=true")
    if request.include_kroko_embedded:
        # This backend pulls a vendor binary at build time. A pinned checksum is recommended
        # for production hardening, but should not be required for dev/test rebuilds.
        env_file = os.path.join(PROJECT_ROOT, ".env")
        sha = (_read_env_values(env_file, ["KROKO_SERVER_SHA256"]).get("KROKO_SERVER_SHA256") or "").strip()
        build_args.append("--build-arg")
        build_args.append("INCLUDE_KROKO_EMBEDDED=true")
        if sha:
            build_args.append("--build-arg")
            build_args.append(f"KROKO_SERVER_SHA256={sha}")
    if request.include_tone:
        build_args.append("--build-arg")
        build_args.append("INCLUDE_TONE=true")
    if request.include_silero:
        build_args.append("--build-arg")
        build_args.append("INCLUDE_SILERO=true")

    if not build_args:
        return RebuildResponse(
            success=False,
            message="No backends selected for rebuild",
            phase="error"
        )
    
    # Update .env file with new backend settings AND build args BEFORE rebuild
    env_file = os.path.join(PROJECT_ROOT, ".env")
    env_updates = {}
    previous_env = _read_env_values(
        env_file,
        [
            "KOKORO_VOICE",
            "KOKORO_LANG",
            "KOKORO_MODE",
            "KOKORO_MODEL_PATH",
        ],
    )
    
    # Set build args in .env so docker-compose.yml picks them up
    if request.include_faster_whisper:
        env_updates["INCLUDE_FASTER_WHISPER"] = "true"
    if request.include_whisper_cpp:
        env_updates["INCLUDE_WHISPER_CPP"] = "true"
    if request.include_melotts:
        env_updates["INCLUDE_MELOTTS"] = "true"
    if request.include_kroko_embedded:
        env_updates["INCLUDE_KROKO_EMBEDDED"] = "true"
    if request.include_tone:
        env_updates["INCLUDE_TONE"] = "true"
    if request.include_silero:
        env_updates["INCLUDE_SILERO"] = "true"

    if request.stt_backend:
        env_updates["LOCAL_STT_BACKEND"] = request.stt_backend
        if request.stt_model:
            if request.stt_backend == "faster_whisper":
                env_updates["FASTER_WHISPER_MODEL"] = request.stt_model
            elif request.stt_backend == "whisper_cpp":
                env_updates["WHISPER_CPP_MODEL_PATH"] = request.stt_model
            elif request.stt_backend == "kroko":
                env_updates["KROKO_EMBEDDED"] = "1"
                env_updates["KROKO_MODEL_PATH"] = request.stt_model
            elif request.stt_backend == "sherpa":
                env_updates["SHERPA_MODEL_PATH"] = request.stt_model
            elif request.stt_backend == "tone":
                env_updates["TONE_MODEL_PATH"] = request.stt_model
            elif request.stt_backend == "vosk":
                env_updates["LOCAL_STT_MODEL_PATH"] = request.stt_model

    if request.tts_backend:
        env_updates["LOCAL_TTS_BACKEND"] = request.tts_backend
        if request.tts_voice:
            if request.tts_backend == "melotts":
                env_updates["MELOTTS_VOICE"] = request.tts_voice
            elif request.tts_backend == "piper":
                env_updates["LOCAL_TTS_MODEL_PATH"] = request.tts_voice
            elif request.tts_backend == "kokoro":
                # Backward-compatible: older UI code used to pass the Kokoro *model path* via tts_voice.
                # If it looks like a path, treat it as model_path and preserve (or default) the voice id.
                if "/" in request.tts_voice:
                    env_updates["KOKORO_MODEL_PATH"] = request.tts_voice
                    env_updates["KOKORO_VOICE"] = (previous_env.get("KOKORO_VOICE") or "af_heart").strip() or "af_heart"
                else:
                    env_updates["KOKORO_VOICE"] = request.tts_voice
                    normalized = _normalize_switch_request(SwitchModelRequest(model_type="tts", backend="kokoro", voice=request.tts_voice))
                    if normalized.kokoro_lang:
                        env_updates["KOKORO_LANG"] = normalized.kokoro_lang
            elif request.tts_backend == "silero":
                if request.silero_speaker:
                    env_updates["SILERO_SPEAKER"] = request.silero_speaker
                if request.silero_language:
                    env_updates["SILERO_LANGUAGE"] = request.silero_language
                if request.silero_model_id:
                    env_updates["SILERO_MODEL_ID"] = request.silero_model_id
                env_updates["INCLUDE_SILERO"] = "true"

    if env_updates:
        await run_actor_io(_update_env_file, env_file, env_updates)
    
    try:
        min_free_bytes = DISK_BUILD_BLOCK_BYTES_MELOTTS if request.include_melotts else DISK_BUILD_BLOCK_BYTES
        warn_free_bytes = max(DISK_WARNING_BYTES, min_free_bytes)
        ok, warn_or_err = _disk_build_preflight(
            PROJECT_ROOT,
            min_free_bytes=min_free_bytes,
            warn_free_bytes=warn_free_bytes,
        )
        if not ok:
            return RebuildResponse(
                success=False,
                message=warn_or_err or "Insufficient disk space for rebuild",
                phase="error",
            )

        # Run docker compose build in the updater-runner container so relative binds resolve on the host correctly.
        from api.system import (
            _compose_service_command,
            _compose_operation_binding,
            _run_updater_ephemeral,
        )
        binding = _compose_operation_binding("local_ai_server")
        host_root = binding["host_root"]
        cmd = _compose_service_command(
            "local_ai_server", build=True, build_only=True,
            build_args=build_args, binding=binding,
        )
        code, out = _run_updater_ephemeral(
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=cmd,
            timeout_sec=1800,
        )

        if code != 0:
            output_tail = (out or "")[-1200:] if out else "Unknown error"
            if "no space left on device" in (out or "").lower():
                _, _, free = shutil.disk_usage(PROJECT_ROOT)
                return RebuildResponse(
                    success=False,
                    message=(
                        "Docker build failed: no space left on device. "
                        f"Current free space={_format_bytes(free)} at {PROJECT_ROOT}. "
                        "Free disk space (for example: docker system prune -af) and retry."
                    ),
                    phase="error",
                )
            return RebuildResponse(
                success=False,
                message=f"Docker build failed: {output_tail}",
                phase="error"
            )
        
        # Now recreate the container to use the new image
        from api.system import _recreate_via_compose
        restart = await _recreate_via_compose("local_ai_server", binding=binding)
        if restart.get("status") == "warning" and restart.get("recovery_status") in {"recovered", "failed", "not_needed", "unavailable"}:
            return RebuildResponse(
                success=False, phase="error", status="warning",
                message=restart["message"], recovery_status=restart["recovery_status"],
                service_available=restart.get("service_available"),
                host_command="", health_status=restart.get("health_status"),
                inspection_command=restart.get("inspection_command"), settings_pending=restart.get("settings_pending"),
                remediation=restart.get("remediation"),
            )
        
        backends_enabled = []
        if request.include_faster_whisper:
            backends_enabled.append("Faster-Whisper")
        if request.include_whisper_cpp:
            backends_enabled.append("Whisper.cpp")
        if request.include_melotts:
            backends_enabled.append("MeloTTS")
        if request.include_kroko_embedded:
            backends_enabled.append("Kroko Embedded")
        
        warning_suffix = f" (Warning: {warn_or_err})" if warn_or_err else ""
        return RebuildResponse(
            success=True,
            message=f"Rebuild complete! Enabled: {', '.join(backends_enabled)}{warning_suffix}",
            phase="complete"
        )
    except Exception as e:
        return RebuildResponse(
            success=False,
            message=f"Rebuild failed: {str(e)}",
            phase="error"
        )


async def _query_backend_registry(message: Dict[str, Any]) -> Dict[str, Any]:
    """Query the same authenticated Local AI server used by status/capabilities."""
    from settings import get_setting

    ws_url = get_setting("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
    auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", "") or "").strip()
    try:
        async with websockets.connect(ws_url, open_timeout=5, close_timeout=5, proxy=None) as ws:
            if auth_token:
                await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                auth = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                if auth.get("type") != "auth_response" or auth.get("status") != "ok":
                    raise RuntimeError("Local AI authentication failed")
            await ws.send(json.dumps(message))
            response = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if response.get("type") == "auth_response":
                raise RuntimeError("Local AI authentication required")
            return response
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Failed to connect to local-ai-server: {e}")


@router.get("/backends")
async def list_backends():
    """Get available backends from local-ai-server registry."""
    return await _query_backend_registry({"type": "backends"})


@router.get("/backends/{backend_type}/{backend_name}/schema")
async def get_backend_schema(backend_type: str, backend_name: str):
    """Get config schema for a specific backend."""
    response = await _query_backend_registry({
        "type": "backend_schema",
        "backend_type": backend_type,
        "backend_name": backend_name,
    })
    if "error" in response:
        raise HTTPException(status_code=404, detail=response["error"])
    return response


# ============== Models page: fit, downloads, TTS sample ==============

_GIB = 1024 * 1024 * 1024
LLM_RAM_FACTOR = 1.5  # RAM needed for an LLM = file size x 1.5, rounded up to 0.5 GB
LLM_RAM_STEP_BYTES = _GIB // 2
GPU_SIZE_THRESHOLD_BYTES = 4 * _GIB  # bigger models need a GPU on a CPU-only host
TTS_SAMPLE_TIMEOUT_SECONDS = 15
TTS_SAMPLE_DEFAULT_TEXT = "Hello, thanks for calling. How can I help you today?"
_QUALITY_LABELS = {"x_low": "Faster", "low": "Faster", "medium": "Natural", "high": "Clearer"}
_LOCAL_AI_UNREACHABLE = "Local AI server is not reachable"


def _gb(num_bytes: int) -> str:
    return f"{round(num_bytes / _GIB, 1):g} GB"


def _model_fit(
    model_type: str,
    model: Dict[str, Any],
    *,
    free_disk_bytes: Optional[int],
    memory_bytes: Optional[int],
    gpu_available: Optional[bool],
    installed: bool,
) -> Dict[str, Any]:
    """Fit verdict for one catalog row on this server."""
    from api.wizard import DISK_BLOCK_BYTES

    size = int((model.get("size_mb") or 0) * 1024 * 1024)
    if size <= 0:
        return {"status": "unknown", "label": "Size unknown", "needed_ram_bytes": None}
    needed_ram = None
    if model_type == "llm":
        needed_ram = math.ceil(size * LLM_RAM_FACTOR / LLM_RAM_STEP_BYTES) * LLM_RAM_STEP_BYTES
    if gpu_available is False and (model.get("gpu_recommended") or size > GPU_SIZE_THRESHOLD_BYTES):
        return {"status": "needs_gpu", "label": "Needs GPU", "needed_ram_bytes": needed_ram}
    if needed_ram is not None:
        if memory_bytes is None:
            return {"status": "unknown", "label": "Memory unknown", "needed_ram_bytes": needed_ram}
        if needed_ram > memory_bytes:
            return {
                "status": "needs_ram",
                "label": f"Needs {_gb(needed_ram)} RAM · {_gb(memory_bytes)} available",
                "needed_ram_bytes": needed_ram,
            }
    if not installed and free_disk_bytes is not None:
        # Same rule as the wizard download preflight: archives need room to extract.
        url = str(model.get("download_url") or "").lower()
        is_archive = model.get("is_archive") or any(x in url for x in (".zip", ".tar", ".tgz"))
        if free_disk_bytes < max(DISK_BLOCK_BYTES, size * (3 if is_archive else 2)):
            return {"status": "needs_disk", "label": f"Needs disk · {_gb(free_disk_bytes)} free", "needed_ram_bytes": needed_ram}
    label = model.get("size_display") or _format_bytes(size)
    return {"status": "fits", "label": f"Fits · {label}", "needed_ram_bytes": needed_ram}


def _free_disk_bytes(path: str) -> Optional[int]:
    try:
        return int(shutil.disk_usage(path if os.path.exists(path) else os.path.dirname(path)).free)
    except Exception:
        return None


def _local_ai_memory_bytes() -> Optional[int]:
    """local_ai_server container memory limit, or host RAM when it has none."""
    try:
        import docker

        limit = docker.from_env().containers.get("local_ai_server").attrs.get("HostConfig", {}).get("Memory") or 0
        if int(limit) > 0:
            return int(limit)
    except Exception:
        pass
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return None


def _installed_model_ids(model_type: str, rows: List[Dict[str, Any]], models_dir: str) -> set:
    installed = set()
    for row in rows:
        path = row.get("model_path")
        if not path:
            continue
        candidates = [os.path.join(models_dir, model_type, path), os.path.join(models_dir, "kroko", path)]
        if any(os.path.exists(c) for c in candidates):
            installed.add(row["id"])
    return installed


def _source_page_url(download_url: Optional[str]) -> Optional[str]:
    if not download_url:
        return None
    hf = re.match(r"^(" + re.escape("https://huggingface.co/") + r"[^/]+/[^/]+)/(?:resolve|blob)/", download_url)
    if hf:
        return hf.group(1)
    gh = re.match(r"^(" + re.escape("https://github.com/") + r"[^/]+/[^/]+)/releases/download/([^/]+)/", download_url)
    if gh:
        return f"{gh.group(1)}/releases/tag/{gh.group(2)}"
    return None


def _gpu_setting() -> Optional[bool]:
    from settings import get_setting

    raw = (get_setting("GPU_AVAILABLE", "") or "").strip()
    return _truthy(raw) if raw else None


async def _local_ai_exchange(messages: List[Dict[str, Any]], timeout: float) -> List[Dict[str, Any]]:
    """Send messages over one authenticated connection; return the matching *_response for each."""
    from settings import get_setting

    ws_url = get_setting("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
    auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", "") or "").strip()

    async def run() -> List[Dict[str, Any]]:
        async with websockets.connect(ws_url, open_timeout=5, close_timeout=5, proxy=None) as ws:
            if auth_token:
                await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                auth = json.loads(await ws.recv())
                if auth.get("type") != "auth_response" or auth.get("status") != "ok":
                    raise ConnectionError("Local AI authentication failed")
            replies = []
            for message in messages:
                await ws.send(json.dumps(message))
                expected = message["type"].replace("_request", "") + "_response"
                while True:
                    reply = json.loads(await ws.recv())
                    if reply.get("type") == expected:
                        replies.append(reply)
                        break
            return replies

    try:
        return await asyncio.wait_for(run(), timeout=timeout)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Local AI server did not answer in time")
    except Exception:
        raise HTTPException(status_code=503, detail=_LOCAL_AI_UNREACHABLE)


def _active_paths(status: Dict[str, Any]) -> set:
    models = status.get("models") or {}
    paths = [(models.get(kind) or {}).get("path") for kind in ("stt", "tts", "llm")]
    paths += [(status.get(key) or {}).get("model_path") for key in ("kroko", "kokoro")]
    return {os.path.basename(str(p).rstrip("/")) for p in paths if p}


def _catalog_row(model_type: str, model: Dict[str, Any], **state: Any) -> Dict[str, Any]:
    language = model.get("language")
    languages = model.get("supported_languages") or ([language] if language and language != "multi" else [])
    return {
        "id": model["id"],
        "type": model_type,
        "name": model.get("name") or model["id"],
        "backend": model.get("backend") or ("llama_cpp" if model_type == "llm" else None),
        "size_bytes": int((model.get("size_mb") or 0) * 1024 * 1024),
        "language": language,
        "languages": list(languages),
        "gender": model.get("gender"),
        "speaker": model.get("speaker"),
        "description": model.get("description"),
        "quality": model.get("quality"),
        "quality_label": _QUALITY_LABELS.get(model.get("quality")),
        "recommended": bool(model.get("recommended")),
        "download_url": model.get("download_url"),
        "source_page_url": _source_page_url(model.get("download_url")),
        **state,
    }


def _language_matches(model: Dict[str, Any], language: str) -> bool:
    from api.models_catalog import _multi_model_supports

    model_language = str(model.get("language") or "")
    if model_language == "multi":
        return _multi_model_supports(model, language)
    wanted = language.strip().lower()
    have = model_language.lower()
    return have == wanted or have.split("-", 1)[0] == wanted.split("-", 1)[0] and "-" not in wanted


@router.get("/catalog/fit")
async def get_catalog_fit(model_type: Literal["stt", "tts", "llm"] = Query(..., alias="type"), language: Optional[str] = None):
    """Catalog rows with installed/active state and a fit verdict for this server, recommended first."""
    from api import models_catalog
    from settings import PROJECT_ROOT

    rows = models_catalog.get_full_catalog().get(model_type, [])
    if language:
        rows = [row for row in rows if _language_matches(row, language)]
    models_dir = os.path.join(PROJECT_ROOT, "models")
    free_disk = await asyncio.to_thread(_free_disk_bytes, models_dir)
    memory = await asyncio.to_thread(_local_ai_memory_bytes)
    installed = await asyncio.to_thread(_installed_model_ids, model_type, rows, models_dir)
    gpu = _gpu_setting()
    try:
        active = _active_paths((await _local_ai_exchange([{"type": "status"}], timeout=5))[0])
    except HTTPException:
        active = set()

    models = []
    for row in rows:
        is_installed = row["id"] in installed
        models.append(_catalog_row(
            model_type, row,
            installed=is_installed,
            active=bool(row.get("model_path")) and os.path.basename(str(row["model_path"]).rstrip("/")) in active,
            fit=_model_fit(model_type, row, free_disk_bytes=free_disk, memory_bytes=memory,
                           gpu_available=gpu, installed=is_installed),
        ))
    models.sort(key=lambda m: (not m["recommended"], not m["installed"], m["name"].lower()))
    return {
        "free_disk_bytes": free_disk,
        "container_memory_available_bytes": memory,
        "gpu_available": gpu,
        "models": models,
    }


def _download_error(message: str) -> Dict[str, Any]:
    status = re.search(r"HTTP Error (\d{3})", message)
    low = message.lower()
    if status:
        reason = "http_status"
    elif "no space left" in low or "errno 28" in low or "disk space" in low:
        reason = "disk_space"
    elif "urlopen error" in low or "timed out" in low or "connection" in low or "name or service" in low:
        reason = "network"
    else:
        reason = "other"
    return {"reason": reason, "http_status": int(status.group(1)) if status else None, "message": message}


def _iso(ts: Optional[float]) -> Optional[str]:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else None


@router.get("/downloads")
async def list_downloads():
    """Latest wizard download job per model, with queued/downloading/done/failed state."""
    from api import wizard

    with wizard._download_jobs_lock:
        jobs = sorted(wizard._download_jobs.values(), key=lambda j: j.created_at)
        snapshot = [(j, dict(j.progress)) for j in jobs]
    latest: Dict[str, Dict[str, Any]] = {}
    attempts: Dict[str, int] = {}
    for job, progress in snapshot:
        model_id = progress.get("current_file") or job.kind
        attempts[model_id] = attempts.get(model_id, 0) + 1
        done, total = int(progress.get("bytes_downloaded") or 0), int(progress.get("total_bytes") or 0)
        if job.completed:
            state = "done"
        elif not job.running:
            state = "failed"
        else:
            state = "downloading" if done or total else "queued"
        latest[model_id] = {
            "model_id": model_id,
            "state": state,
            "percent": int(progress.get("percent") or 0),
            "bytes_done": done,
            "bytes_total": total,
            "error": _download_error(job.error or "Download failed") if state == "failed" else None,
            "attempts": attempts[model_id],
            "started_at": _iso(progress.get("start_time") or job.created_at),
            "finished_at": _iso(job.finished_at),
        }
    return {"downloads": list(latest.values())}


class TTSSampleRequest(BaseModel):
    model_id: str
    text: Optional[str] = Field(default=None, max_length=200)


def _pcm16_wav(pcm: bytes, sample_rate: int) -> bytes:
    """Mono 16-bit PCM WAV built in memory."""
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1,
        sample_rate, sample_rate * 2, 2, 16, b"data", len(pcm),
    )
    return header + pcm


@router.post("/tts-sample")
async def tts_sample(request: TTSSampleRequest):
    """Speak a short sample with an installed, loaded TTS voice on the local AI server."""
    from api import models_catalog
    from settings import PROJECT_ROOT

    rows = models_catalog.get_full_catalog().get("tts", [])
    model = next((row for row in rows if row["id"] == request.model_id), None)
    installed = await asyncio.to_thread(_installed_model_ids, "tts", [model] if model else [], os.path.join(PROJECT_ROOT, "models"))
    if not model or model["id"] not in installed:
        raise HTTPException(status_code=404, detail="TTS model is not installed")

    text = (request.text or "").strip() or TTS_SAMPLE_DEFAULT_TEXT
    status_reply = await _local_ai_exchange([{"type": "status"}], timeout=5)
    if os.path.basename(str(model["model_path"]).rstrip("/")) not in _active_paths(status_reply[0]):
        raise HTTPException(status_code=409, detail="Switch to this voice before playing a sample")
    reply = (await _local_ai_exchange([{
        "type": "tts_request", "text": text, "call_id": "admin-tts-sample",
        "request_id": f"tts-sample-{uuid.uuid4().hex[:8]}", "encoding": "linear16", "sample_rate_hz": 16000,
    }], timeout=TTS_SAMPLE_TIMEOUT_SECONDS))[0]
    if str(reply.get("encoding")).lower() not in {"linear16", "pcm16", "slin16"}:
        raise HTTPException(status_code=502, detail="Local AI server returned an unsupported audio format")
    pcm = base64.b64decode(reply.get("audio_data") or "")
    return Response(content=_pcm16_wav(pcm, int(reply.get("sample_rate_hz") or 16000)), media_type="audio/wav")

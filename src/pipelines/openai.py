"""
# Milestone7: OpenAI cloud component adapters for configurable pipelines.

This module provides concrete STT, LLM, and TTS adapters that integrate with
OpenAI's Realtime WebSocket API, Chat Completions REST API, and audio.speech
endpoint. The adapters mirror the contract defined in `base.py` so that
`PipelineOrchestrator` can wire them into call flows alongside other providers.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
import wave
from datetime import datetime, timezone
from io import BytesIO
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlparse

import aiohttp
import websockets

from ..core.assistant_model import AssistantTurn
from ..audio import (
    convert_pcm16le_to_target_format,
    resample_audio,
    resolve_output_resampler_policy,
)
from ..config import AppConfig, OpenAIProviderConfig, resolve_openai_tts_transport
from ..utils.provider_catalog import provider_default, provider_models
from ..logging_config import get_logger
from .base import LLMComponent, STTComponent, TTSComponent, LLMResponse, parse_tool_call_arguments
from .openai_realtime_tts import RealtimeTTSPool
from ..tools.registry import tool_registry
from ..core.no_input_watchdog import _coerce_bool

logger = get_logger(__name__)

# Longest wait for an opt-in prompt prefill (prefill_prompt) before the first real request goes ahead anyway.
PREFILL_WAIT_SEC = 12.0
# Hosted APIs that manage their own prompt caching; prefill there only adds a billed request.
HOSTED_LLM_HOSTS = ("api.openai.com", "api.groq.com", "openrouter.ai", "api.together.xyz")


# Shared helpers -----------------------------------------------------------------

def _speech_retry_available(url: str) -> bool:
    # Compatible gateways own their own model lifecycle. A Realtime model
    # cannot be POSTed to the Speech endpoint or silently change transports.
    if _url_host(url) != "api.openai.com":
        return True
    cutoff = next((m.get("shutdown_date") for m in provider_models("openai", "tts")
                   if m["id"] == "tts-1"), None)
    return bool(cutoff and datetime.now(timezone.utc).date().isoformat() < cutoff)


def _url_host(url: str) -> str:
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except Exception:
        return ""


def _merge_dicts(base: Dict[str, Any], override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = dict(base or {})
    if override:
        for key, value in override.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = _merge_dicts(merged[key], value)
            elif value is not None:
                merged[key] = value
    return merged


def _bytes_per_sample(encoding: str) -> int:
    fmt = (encoding or "").lower()
    if fmt in ("ulaw", "mulaw", "mu-law", "g711_ulaw"):
        return 1
    return 2


def _chunk_audio(audio_bytes: bytes, encoding: str, sample_rate: int, chunk_ms: int) -> Iterable[bytes]:
    if not audio_bytes:
        return
    bytes_per_sample = _bytes_per_sample(encoding)
    frame_size = max(bytes_per_sample, int(sample_rate * (chunk_ms / 1000.0) * bytes_per_sample))
    for idx in range(0, len(audio_bytes), frame_size):
        yield audio_bytes[idx : idx + frame_size]


def _make_ws_headers(options: Dict[str, Any]) -> Iterable[tuple[str, str]]:
    headers = [
        ("Authorization", f"Bearer {options['api_key']}"),
        ("User-Agent", "Asterisk-AI-Voice-Agent/1.0"),
    ]
    if options.get("api_version", "ga").lower() == "beta":
        headers.append(("OpenAI-Beta", "realtime=v1"))
    if options.get("organization"):
        headers.append(("OpenAI-Organization", options["organization"]))
    if options.get("project"):
        headers.append(("OpenAI-Project", options["project"]))
    return headers


def _tool_call_slot(accum: Dict[int, Dict[str, Any]], tc_delta: Dict[str, Any]) -> int:
    """Pick the accumulator slot a streamed tool call delta belongs to.

    OpenAI sends an ``index`` on every delta. OpenAI-compatible servers (Gemini,
    Ollama and others) may omit it or reuse one index for different calls; without
    this, every call would share a slot and overwrite each other's name and
    concatenate their arguments. A known id takes precedence over the index.
    An unseen id at an occupied index starts a new call. Anonymous fragments
    continue the most recently updated call for their index, or overall when
    the index is missing. Slots retain their original response ordering.
    """
    call_id = tc_delta.get("id")
    index = tc_delta.get("index")
    if call_id:
        for slot, entry in accum.items():
            if entry["id"] == call_id:
                return slot
    if index is not None:
        same_index = [slot for slot, entry in accum.items() if entry["index"] == index]
        if not same_index:
            return index if index not in accum else max(accum) + 1
        slot = same_index[-1]
        # Ollama sends distinct calls, each with its own id, all at index 0
        if call_id and accum[slot]["id"] and accum[slot]["id"] != call_id:
            return max(accum) + 1
        return slot
    if not call_id and not (tc_delta.get("function") or {}).get("name") and accum:
        return next(reversed(accum))
    return max(accum) + 1 if accum else 0


def _make_http_headers(options: Dict[str, Any]) -> Dict[str, str]:
    headers = {
        "Authorization": f"Bearer {options['api_key']}",
        "Content-Type": "application/json",
        "User-Agent": "Asterisk-AI-Voice-Agent/1.0",
    }
    if options.get("organization"):
        headers["OpenAI-Organization"] = options["organization"]
    if options.get("project"):
        headers["OpenAI-Project"] = options["project"]
    return headers


def _decode_audio_payload(raw_bytes: bytes) -> bytes:
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return raw_bytes

    audio_b64 = payload.get("data") or payload.get("audio")
    if not audio_b64:
        return raw_bytes
    try:
        return base64.b64decode(audio_b64)
    except (base64.binascii.Error, TypeError):
        logger.warning("Failed to base64 decode OpenAI audio payload")
        return raw_bytes


# OpenAI Speech-to-Text Adapter --------------------------------------------------


class OpenAISTTAdapter(STTComponent):
    """OpenAI Speech-to-Text adapter using /v1/audio/transcriptions (Whisper-style REST)."""

    requires_utterance_buffer = True

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: OpenAIProviderConfig,
        options: Optional[Dict[str, Any]] = None,
        *,
        session_factory: Optional[Callable[[], aiohttp.ClientSession]] = None,
    ):
        self.component_key = component_key
        self._app_config = app_config
        self._provider_defaults = provider_config
        self._pipeline_defaults = options or {}
        self._session_factory = session_factory
        self._session: Optional[aiohttp.ClientSession] = None
        self._default_timeout = float(self._pipeline_defaults.get("request_timeout_sec", provider_config.response_timeout_sec))

    async def start(self) -> None:
        logger.debug(
            "OpenAI STT adapter initialized",
            component=self.component_key,
            default_model=getattr(self._provider_defaults, "stt_model", "whisper-1"),
        )

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def open_call(self, call_id: str, options: Dict[str, Any]) -> None:
        await self._ensure_session()

    async def close_call(self, call_id: str) -> None:
        return

    async def validate_connectivity(self, options: Dict[str, Any]) -> Dict[str, Any]:
        # The base validator expects URLs/credentials in the options dict. For OpenAI modular providers
        # those values typically live in provider defaults, so we validate using composed options.
        merged = self._compose_options(options or {})
        binding_error = self._probe_key_binding_error(options, merged)
        if binding_error:
            return binding_error
        return await super().validate_connectivity(merged)

    async def transcribe(
        self,
        call_id: str,
        audio_pcm16: bytes,
        sample_rate_hz: int,
        options: Dict[str, Any],
    ) -> str:
        if not audio_pcm16:
            return ""

        await self._ensure_session()
        assert self._session

        merged = self._compose_options(options)
        api_key = merged.get("api_key")
        if not api_key:
            raise RuntimeError("OpenAI STT requires an API key")

        fallback_model = (getattr(self._provider_defaults, "stt_model", None) or "whisper-1").strip()
        requested_model = str(merged.get("model") or "").strip()
        # Avoid obvious cross-provider model drift when swapping STT providers in a pipeline editor.
        # Example: Groq STT model `whisper-large-v3-turbo` carried into OpenAI STT causes 404 and a silent call.
        if (
            not requested_model
            or "/" in requested_model
            or requested_model.startswith("whisper-large-")
            or requested_model in {"whisper-large-v3", "whisper-large-v3-turbo", "distil-whisper-large-v3-en"}
        ):
            if requested_model and requested_model != fallback_model:
                logger.warning(
                    "OpenAI STT model looks invalid for OpenAI; falling back",
                    call_id=call_id,
                    requested_model=requested_model,
                    fallback_model=fallback_model,
                )
            merged["model"] = fallback_model

        # Validate response_format per model family (per OpenAI speech-to-text guide).
        model_lower = str(merged.get("model") or "").strip().lower()
        response_format = str(merged.get("response_format") or "json").strip().lower()
        if model_lower == "gpt-transcribe" or (model_lower.startswith("gpt-4o-") and "transcribe" in model_lower):
            if model_lower == "gpt-4o-transcribe-diarize":
                allowed_formats = {"json", "text", "diarized_json"}
            else:
                allowed_formats = {"json"} if model_lower.startswith("gpt-4o-") else {"json", "text"}
            if response_format not in allowed_formats:
                logger.warning(
                    "OpenAI STT response_format not supported for selected model; falling back to json",
                    call_id=call_id,
                    model=model_lower,
                    requested_response_format=response_format,
                )
                response_format = "json"
                merged["response_format"] = response_format
        if response_format == "diarized_json" and model_lower != "gpt-4o-transcribe-diarize":
            logger.warning(
                "OpenAI STT diarized_json requires gpt-4o-transcribe-diarize; falling back to json",
                call_id=call_id,
                model=model_lower,
            )
            merged["response_format"] = "json"

        # timestamp_granularities[] is only supported for whisper-1.
        if merged.get("timestamp_granularities") and model_lower != "whisper-1":
            logger.warning(
                "OpenAI STT timestamp_granularities is only supported for whisper-1; ignoring",
                call_id=call_id,
                model=model_lower,
            )
            merged["timestamp_granularities"] = None

        # Prompting is not supported for diarize model; ignore to avoid request failure.
        if merged.get("prompt") and model_lower == "gpt-4o-transcribe-diarize":
            logger.warning(
                "OpenAI STT prompt is not supported for gpt-4o-transcribe-diarize; ignoring",
                call_id=call_id,
            )
            merged["prompt"] = None

        wav_bytes = _pcm16le_to_wav(audio_pcm16, sample_rate_hz)
        def _build_form(model: str) -> aiohttp.FormData:
            form = aiohttp.FormData()
            form.add_field("file", wav_bytes, filename="audio.wav", content_type="audio/wav")
            form.add_field("model", str(model))
            if merged.get("language"):
                form.add_field("language", str(merged["language"]))
            if merged.get("prompt"):
                form.add_field("prompt", str(merged["prompt"]))
            if merged.get("temperature") is not None:
                form.add_field("temperature", str(merged["temperature"]))
            if merged.get("response_format"):
                form.add_field("response_format", str(merged["response_format"]))
            timestamp_granularities = merged.get("timestamp_granularities")
            if timestamp_granularities:
                for val in list(timestamp_granularities):
                    form.add_field("timestamp_granularities[]", str(val))
            return form

        headers = {
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "Asterisk-AI-Voice-Agent/1.0",
        }

        url = merged["stt_base_url"]
        timeout_sec = float(merged.get("request_timeout_sec", self._default_timeout))
        request_id = f"openai-stt-{uuid.uuid4().hex[:12]}"

        async def _post(model: str) -> tuple[int, bytes, str, float]:
            started_at = time.perf_counter()
            async with self._session.post(
                url,
                data=_build_form(model),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout_sec),
            ) as resp:
                raw = await resp.read()
                body_text = raw.decode("utf-8", errors="ignore")
                latency_ms = (time.perf_counter() - started_at) * 1000.0
                if resp.status >= 400:
                    logger.error(
                        "OpenAI STT request failed",
                        call_id=call_id,
                        request_id=request_id,
                        status=resp.status,
                        model=model,
                        body_preview=body_text[:200],
                    )
                return resp.status, raw, body_text, latency_ms

        status, body, body_text, latency_ms = await _post(str(merged["model"]))
        if status >= 400:
            body_lower = (body_text or "").lower()
            # If a model is invalid/unavailable, retry with whisper-1 (or provider default) to avoid silent calls.
            if status in {400, 404} and ("does not exist" in body_lower or "invalid model" in body_lower) and str(merged["model"]) != fallback_model:
                logger.warning(
                    "OpenAI STT model rejected; retrying with fallback model",
                    call_id=call_id,
                    request_id=request_id,
                    requested_model=str(merged["model"]),
                    fallback_model=fallback_model,
                    status=status,
                    body_preview=(body_text or "")[:200],
                )
                status, body, body_text, latency_ms = await _post(fallback_model)
                merged["model"] = fallback_model

        if status >= 400:
            raise RuntimeError(f"OpenAI STT request failed (status {status}): {(body_text or '')[:256]}")

        transcript = self._parse_transcript(body, response_format=merged.get("response_format") or "json")
        logger.info(
            "OpenAI STT transcript received",
            call_id=call_id,
            request_id=request_id,
            latency_ms=round(latency_ms, 2),
            transcript_length=len(transcript or ''),
        )
        logger.debug(
            "Caller transcript preview", call_id=call_id,
            transcript_preview=(transcript or '')[:80],
        )
        return transcript or ""

    async def _ensure_session(self) -> None:
        if self._session and not self._session.closed:
            return
        factory = self._session_factory or aiohttp.ClientSession
        self._session = factory()

    @staticmethod
    def _parse_transcript(payload: bytes, *, response_format: str) -> str:
        fmt = (response_format or "json").lower()
        if fmt == "text":
            return payload.decode("utf-8", errors="ignore").strip()

        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception:
            return payload.decode("utf-8", errors="ignore").strip()

        text = data.get("text")
        if isinstance(text, str):
            return text.strip()
        return ""

    def _compose_options(self, runtime_options: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        runtime_options = runtime_options or {}
        model = runtime_options.get(
            "model",
            runtime_options.get(
                "stt_model",
                self._pipeline_defaults.get("model", self._pipeline_defaults.get("stt_model", getattr(self._provider_defaults, "stt_model", "whisper-1"))),
            ),
        )

        return {
            "api_key": runtime_options.get("api_key", self._pipeline_defaults.get("api_key", self._provider_defaults.api_key)),
            "stt_base_url": runtime_options.get(
                "stt_base_url",
                runtime_options.get("base_url", self._pipeline_defaults.get("stt_base_url", getattr(self._provider_defaults, "stt_base_url", "https://api.openai.com/v1/audio/transcriptions"))),
            ),
            "model": model,
            "language": runtime_options.get("language", self._pipeline_defaults.get("language", None)),
            "prompt": runtime_options.get("prompt", self._pipeline_defaults.get("prompt", None)),
            "response_format": runtime_options.get("response_format", self._pipeline_defaults.get("response_format", "json")),
            "temperature": runtime_options.get("temperature", self._pipeline_defaults.get("temperature")),
            "timestamp_granularities": runtime_options.get("timestamp_granularities", self._pipeline_defaults.get("timestamp_granularities")),
            "request_timeout_sec": float(runtime_options.get("request_timeout_sec", self._pipeline_defaults.get("request_timeout_sec", self._default_timeout))),
        }


def _pcm16le_to_wav(audio_pcm16: bytes, sample_rate_hz: int) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate_hz))
        wf.writeframes(audio_pcm16)
    return buf.getvalue()


# Milestone7: OpenAI Chat/Reatime LLM Adapter ------------------------------------


class OpenAILLMAdapter(LLMComponent):
    """# Milestone7: OpenAI LLM adapter supporting Chat Completions and Realtime."""

    supports_streaming = True
    supports_stream_result = True

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: OpenAIProviderConfig,
        options: Optional[Dict[str, Any]] = None,
        *,
        session_factory: Optional[Callable[[], aiohttp.ClientSession]] = None,
    ):
        self.component_key = component_key
        self._app_config = app_config
        self._provider_defaults = provider_config
        self._pipeline_defaults = options or {}
        self._session_factory = session_factory
        self._session: Optional[aiohttp.ClientSession] = None
        self._default_timeout = float(self._pipeline_defaults.get("response_timeout_sec", provider_config.response_timeout_sec))
        # call_id -> background request that loads the system prompt into a self-hosted server's cache
        self._prefill_by_call: dict = {}
        self._prefill_warned: set = set()

    async def start(self) -> None:
        logger.debug(
            "OpenAI LLM adapter initialized",
            component=self.component_key,
            default_model=self._provider_defaults.chat_model,
        )

    async def stop(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def open_call(self, call_id: str, options: Dict[str, Any]) -> None:
        # Opt-in (prefill_prompt): a self-hosted server with a cold prompt cache reads the whole system prompt
        # and tool schemas on the first turn, which can take seconds on CPU-offloaded models. Send a 1-token
        # request with the same prompt and tools now, while the greeting plays, so the first reply is quick.
        merged = self._compose_options(options)
        raw = merged.get("prefill_prompt")
        enabled = False if raw is None else _coerce_bool(raw, None)
        if enabled is None:
            if "invalid" not in self._prefill_warned:
                self._prefill_warned.add("invalid")
                logger.warning("Ignoring invalid prefill_prompt value; expected true or false", value=str(raw)[:40])
            return
        if not enabled or merged.get("use_realtime") or not merged.get("system_prompt"):
            return
        host = (urlparse(str(merged.get("chat_base_url") or "")).hostname or "").lower()
        if "hosted" not in self._prefill_warned and any(host == h or host.endswith("." + h) for h in HOSTED_LLM_HOSTS):
            self._prefill_warned.add("hosted")
            logger.warning(
                "prefill_prompt is meant for self-hosted servers; against a hosted API it adds a billed request per call",
                host=host,
            )
        self._prefill_by_call[call_id] = asyncio.ensure_future(self._prefill_prompt(call_id, merged))

    async def close_call(self, call_id: str) -> None:
        task = self._prefill_by_call.pop(call_id, None)
        if task is not None and not task.done():
            task.cancel()

    async def _prefill_prompt(self, call_id: str, merged: Dict[str, Any]) -> None:
        started = time.monotonic()
        try:
            await self._ensure_session()
            assert self._session
            # Same system prompt and tools as a real turn, so the server's cached prefix matches it.
            tool_schemas = self._in_call_tool_schemas(merged, tool_registry)
            payload = self._build_chat_payload(".", {}, merged, has_tools=bool(tool_schemas))
            payload.pop("max_completion_tokens", None)
            payload["max_tokens"] = 1
            if tool_schemas:
                payload["tools"] = tool_schemas
                payload["tool_choice"] = "auto"
            url = merged["chat_base_url"].rstrip("/") + "/chat/completions"
            async with self._session.post(
                url, json=payload, headers=_make_http_headers(merged), timeout=aiohttp.ClientTimeout(total=30)
            ) as response:
                await response.read()
                status = response.status
            logger.info(
                "LLM prompt prefilled",
                call_id=call_id,
                status=status,
                elapsed_ms=round((time.monotonic() - started) * 1000),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("LLM prompt prefill failed", call_id=call_id, error_type=type(exc).__name__)

    async def _await_prefill(self, call_id: str) -> None:
        task = self._prefill_by_call.pop(call_id, None)
        if task is None or task.done():
            return
        # Waiting (bounded) keeps the first request on the server slot that now holds the prompt.
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=PREFILL_WAIT_SEC)
        except Exception:
            logger.debug("LLM prompt prefill wait ended early", call_id=call_id)

    async def validate_connectivity(self, options: Dict[str, Any]) -> Dict[str, Any]:
        """Override to merge provider defaults with options for validation."""
        defaults = self._compose_options({})
        merged = {
            "chat_base_url": defaults["chat_base_url"],
            "api_key": defaults["api_key"],
        }
        merged.update(options)
        # Backward compatible: allow legacy `base_url` to behave as `chat_base_url` for OpenAI-compatible endpoints.
        # If both are present, treat `chat_base_url` as authoritative.
        if "base_url" in options and "chat_base_url" not in options:
            # Avoid applying known cross-provider leftovers (e.g., Groq base_url carried into OpenAI).
            legacy_base = str(options.get("base_url") or "").strip()
            if _url_host(legacy_base) != "api.groq.com":
                merged["chat_base_url"] = options["base_url"]
        # Avoid validator selecting the wrong URL (it prioritizes `base_url`).
        merged.pop("base_url", None)
        # If options contain an incompatible model, don't let it override validation.
        if "model" in options and "chat_model" not in options:
            if not str(options.get("model") or "").startswith(("gpt-", "o", "chatgpt")):
                merged.pop("model", None)
        binding_error = self._probe_key_binding_error(options, merged)
        if binding_error:
            return binding_error
        return await super().validate_connectivity(merged)

    async def generate(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
    ) -> str | LLMResponse:
        merged = self._compose_options(options)
        if not merged["api_key"]:
            raise RuntimeError("OpenAI LLM requires an API key")

        use_realtime = bool(merged.get("use_realtime"))
        if use_realtime:
            return await self._generate_realtime(call_id, transcript, context, merged)

        await self._ensure_session()
        assert self._session
        await self._await_prefill(call_id)
        if isinstance(context, AssistantTurn):
            # It sends its own tools, which may not be in the registry.
            payload = self._build_chat_payload(transcript, context, merged, has_tools=bool(context.schemas))
            return await context.send(self._session, merged["chat_base_url"].rstrip("/") + "/chat/completions",
                                      payload, headers=_make_http_headers(merged))

        # Tool support: tool allowlists are resolved per-context by the engine and passed in via `merged["tools"]`.
        # Do not gate tools by provider-level flags; contexts are the source of truth for tool availability.
        tool_schemas = self._in_call_tool_schemas(merged, tool_registry)
        payload = self._build_chat_payload(transcript, context, merged, has_tools=bool(tool_schemas))
        if tool_schemas:
            payload["tools"] = tool_schemas
            payload["tool_choice"] = "auto"

        headers = _make_http_headers(merged)
        url = merged["chat_base_url"].rstrip("/") + "/chat/completions"

        _msgs = payload.get("messages", [])
        _last_msg = _msgs[-1] if _msgs and isinstance(_msgs[-1], dict) else {}
        logger.debug(
            "OpenAI chat completion request",
            call_id=call_id,
            model=payload.get("model"),
            temperature=payload.get("temperature"),
            tools_count=len(payload.get("tools", [])),
            messages_count=len(_msgs),
            last_message_role=_last_msg.get("role", "unknown"),
            last_message_chars=len(str(_last_msg.get("content", ""))),
        )

        retries = 1
        tools_stripped = False
        for attempt in range(retries + 1):
            try:
                async with self._session.post(url, json=payload, headers=headers, timeout=merged["timeout_sec"]) as response:
                    body = await response.text()
                    if response.status >= 400:
                        logger.error(
                            "OpenAI chat completion failed",
                            call_id=call_id,
                            status=response.status,
                            body_preview=body[:128],
                        )
                        # Some OpenAI-compatible endpoints (notably Groq) are not reliable with tool calling.
                        # If the request included tools and the provider reports a tool-calling failure, retry once without tools.
                        if (
                            not tools_stripped
                            and payload.get("tools")
                            and response.status in (400, 422)
                            and ("Failed to call a function" in body or "failed_generation" in body)
                            and attempt < retries
                        ):
                            tools_stripped = True
                            # Restore the configured reasoning effort when
                            # retrying without the model's tool constraints.
                            payload = self._build_chat_payload(transcript, context, merged, has_tools=False)
                            logger.warning(
                                "Tool calling failed; retrying chat completion without tools",
                                call_id=call_id,
                                status=response.status,
                            )
                            continue

                        response.raise_for_status()

                    data = json.loads(body)
                    choices = data.get("choices") or []
                    if not choices:
                        logger.warning("OpenAI chat completion returned no choices", call_id=call_id)
                        return ""

                    message = choices[0].get("message") or {}
                    content = message.get("content", "")
                    raw_tool_calls = message.get("tool_calls")
                    tool_calls = raw_tool_calls or []
                    metadata = {
                        **(data.get("usage") or {}),
                        "finish_reason": choices[0].get("finish_reason"),
                    }
                    if raw_tool_calls is not None and (not isinstance(raw_tool_calls, list) or raw_tool_calls):
                        metadata["had_tool_calls"] = True
                    
                    # Log response
                    log_ctx = {
                        "call_id": call_id,
                        "model": payload.get("model"),
                        "response_length": len(content or ""),
                    }
                    logger.debug("OpenAI chat completion preview", call_id=call_id, preview=(content or "")[:80])
                    if tool_calls:
                        log_ctx["tool_calls"] = len(tool_calls)
                        # Parse tool calls into our standard dict format
                        parsed_tool_calls = []
                        for tc in tool_calls:
                            try:
                                func = tc.get("function", {})
                                name = func.get("name")
                                args = func.get("arguments", "{}")
                                parsed_tool_calls.append({
                                    "id": tc.get("id"),
                                    "name": name,
                                    "parameters": parse_tool_call_arguments(args),
                                    "type": tc.get("type", "function")
                                })
                            except Exception as e:
                                # Preserve denial even when valid siblings survive.
                                metadata["rejected_tool_calls"] = True
                                logger.warning("Failed to parse tool call", error=str(e))
                        
                        logger.info("OpenAI chat completion received with tools", **log_ctx)
                        return LLMResponse(
                            text=content or "",
                            tool_calls=parsed_tool_calls,
                            metadata=metadata,
                        )
                    
                    logger.info("OpenAI chat completion received", **log_ctx)
                    return LLMResponse(text=content or "", tool_calls=[], metadata=metadata)
            except aiohttp.ClientError as e:
                if self._session is None or self._session.closed:
                    logger.info("OpenAI LLM generation cancelled (session closed)", call_id=call_id)
                    return ""

                if attempt == retries:
                    logger.error("OpenAI LLM connection error", call_id=call_id, error=str(e))
                    raise

                logger.warning("OpenAI LLM connection error, retrying", call_id=call_id, error=str(e))
    
    async def _generate_realtime(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        merged: Dict[str, Any],
    ) -> str:
        headers = list(_make_ws_headers(merged))
        websocket = await websockets.connect(
            merged["realtime_base_url"],
            additional_headers=headers,
            max_size=8 * 1024 * 1024,
        )

        session_dict: Dict[str, Any] = {
            "model": merged["realtime_model"],
            "modalities": merged.get("modalities"),
            "instructions": merged.get("system_prompt") or context.get("system_prompt"),
        }
        if merged.get("api_version", "ga").lower() != "beta":
            session_dict["type"] = "realtime"
        session_payload = {
            "type": "session.create",
            "session": session_dict,
        }
        await websocket.send(json.dumps(session_payload))

        messages = self._coalesce_messages(transcript, context, merged)
        request_payload = {
            "type": "response.create",
            "response": {
                "modalities": ["text"],
                "instructions": merged.get("instructions"),
                "metadata": {"component": self.component_key, "call_id": call_id},
                "conversation": {"messages": messages},
            },
        }
        await websocket.send(json.dumps(request_payload))

        buffer: list[str] = []
        try:
            while True:
                message = await asyncio.wait_for(websocket.recv(), timeout=merged["timeout_sec"])
                if isinstance(message, bytes):
                    continue
                payload = json.loads(message)
                event_type = payload.get("type")
                if event_type == "response.output_text.delta":
                    buffer.append(payload.get("delta") or "")
                elif event_type in ("response.output_text.done", "response.completed"):
                    response_text = "".join(buffer).strip()
                    logger.info("OpenAI realtime LLM response", call_id=call_id, response_length=len(response_text))
                    logger.debug("OpenAI realtime LLM response preview", call_id=call_id, preview=response_text[:80])
                    return response_text
                elif event_type == "response.error":
                    logger.error("OpenAI realtime LLM error", call_id=call_id, error=payload.get("error"))
                    break
        finally:
            await websocket.close()
        return ""

    async def generate_stream(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
        *,
        stream_result: Optional[LLMResponse] = None,
    ) -> AsyncIterator[str]:
        """Yield speech and write tool calls and completion status to this turn's result.

        Two timer-driven turns on the same call can overlap during playback.
        Their results must stay independent, including on timeout or cancellation.
        """
        turn = stream_result if stream_result is not None else LLMResponse()
        turn.tool_calls = []
        turn.metadata = {"finish_reason": None}
        merged = self._compose_options(options)
        if not merged["api_key"]:
            raise RuntimeError("OpenAI LLM requires an API key")

        # Realtime transport doesn't support Chat Completions streaming
        if bool(merged.get("use_realtime")):
            result = await self.generate(call_id, transcript, context, options)
            text = result.text if isinstance(result, LLMResponse) else str(result)
            if text:
                yield text
            return

        await self._ensure_session()
        assert self._session
        await self._await_prefill(call_id)
        tool_schemas = self._in_call_tool_schemas(merged, tool_registry)
        payload = self._build_chat_payload(transcript, context, merged, has_tools=bool(tool_schemas))
        payload["stream"] = True

        # Include tools in streaming request so the LLM can return tool calls
        if tool_schemas:
            payload["tools"] = tool_schemas
            payload["tool_choice"] = "auto"

        headers = _make_http_headers(merged)
        url = merged["chat_base_url"].rstrip("/") + "/chat/completions"

        # Accumulate tool call deltas across chunks
        _tool_call_accum: dict = {}  # index -> {id, name, arguments}

        try:
            async with self._session.post(url, json=payload, headers=headers, timeout=merged["timeout_sec"]) as response:
                if response.status >= 400:
                    body = await response.text()
                    logger.error("OpenAI streaming failed", call_id=call_id, status=response.status, body_preview=body[:128])
                    return

                async for line in response.content:
                    line_str = line.decode("utf-8", errors="replace").strip()
                    if not line_str or not line_str.startswith("data: "):
                        continue
                    data_str = line_str[6:]
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                        choices = chunk.get("choices", [])
                        if choices:
                            if choices[0].get("finish_reason"):
                                turn.metadata["finish_reason"] = choices[0]["finish_reason"]
                            delta = choices[0].get("delta", {})
                            content = delta.get("content")
                            if content:
                                yield content

                            # Accumulate tool call deltas
                            for tc_delta in delta.get("tool_calls", []):
                                idx = _tool_call_slot(_tool_call_accum, tc_delta)
                                if idx not in _tool_call_accum:
                                    _tool_call_accum[idx] = {
                                        "id": tc_delta.get("id", ""),
                                        "name": "",
                                        "arguments": "",
                                        "type": tc_delta.get("type", "function"),
                                        "index": tc_delta.get("index"),
                                    }
                                # Insertion order tracks the last updated call;
                                # numeric slots preserve the final response order.
                                entry = _tool_call_accum.pop(idx)
                                _tool_call_accum[idx] = entry
                                if tc_delta.get("index") is not None:
                                    entry["index"] = tc_delta["index"]
                                if tc_delta.get("id"):
                                    entry["id"] = tc_delta["id"]
                                func = tc_delta.get("function", {})
                                if func.get("name"):
                                    entry["name"] = func["name"]
                                arguments = func.get("arguments")
                                if isinstance(arguments, dict):  # the whole object, not a piece of its JSON text
                                    arguments = json.dumps(arguments) if arguments else ""
                                if isinstance(arguments, str):
                                    entry["arguments"] += arguments
                                elif arguments is not None:
                                    # A list, scalar or boolean is not an empty call.
                                    entry["invalid_arguments"] = True
                    except json.JSONDecodeError:
                        continue

            # Parse accumulated tool calls
            if _tool_call_accum:
                for idx in sorted(_tool_call_accum):
                    entry = _tool_call_accum[idx]
                    try:
                        params = parse_tool_call_arguments(entry["arguments"])
                    except (ValueError, TypeError, RecursionError):
                        entry["invalid_arguments"] = True
                    if entry.get("invalid_arguments"):
                        # Substituting {} here could execute a malformed hangup.
                        # Keep independent, well-formed calls from this stream.
                        # Preserve the attempt even if no executable calls remain.
                        turn.metadata["finish_reason"] = "tool_calls"
                        logger.warning("Skipping invalid streamed tool arguments", call_id=call_id)
                        continue
                    turn.tool_calls.append({
                        "id": entry["id"],
                        "name": entry["name"],
                        "parameters": params,
                        "type": entry.get("type", "function"),
                    })
                logger.info(
                    "OpenAI streaming detected tool calls",
                    call_id=call_id,
                    tool_count=len(turn.tool_calls),
                    tools=[tc["name"] for tc in turn.tool_calls],
                )

        except asyncio.TimeoutError as e:
            if _tool_call_accum:
                turn.metadata["finish_reason"] = None
            logger.warning(
                "OpenAI streaming timed out; falling back to serial path",
                call_id=call_id,
                timeout_sec=merged["timeout_sec"],
                error=str(e),
            )
        except aiohttp.ClientError as e:
            if _tool_call_accum:
                turn.metadata["finish_reason"] = None
            logger.error("OpenAI streaming connection error", call_id=call_id, error=str(e))

    async def recover_tool_call(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
        tool_name: str,
    ) -> Optional[List[Dict[str, Any]]]:
        """One non-streaming request with the turn's own tools and messages that requires the model to call ``tool_name``.

        Used by the engine's opt-in transfer recovery. It has its own policy: no retry, no fallback without
        tools, no prose. Object arguments are serialized for the engine's strict JSON
        validators. Other arguments pass through unchanged. Returns None when the
        request fails, is refused (for example a provider without named ``tool_choice``) or times out.
        """
        merged = self._compose_options(options)
        if not merged["api_key"] or merged.get("use_realtime"):
            return None
        # Keep the turn's tools and messages unchanged: a different prompt prefix makes a self-hosted server
        # (llama.cpp, vLLM) re-read the whole conversation instead of reusing its prompt cache. tool_choice forces
        # the target, and the engine still accepts only a call to it.
        schemas = self._in_call_tool_schemas(merged, tool_registry)
        if tool_name not in [s.get("function", {}).get("name") for s in schemas]:
            return None
        await self._ensure_session()
        assert self._session
        await self._await_prefill(call_id)
        payload = self._build_chat_payload(transcript, context, merged, has_tools=True)
        payload["tools"] = schemas
        payload["tool_choice"] = {"type": "function", "function": {"name": tool_name}}
        url = merged["chat_base_url"].rstrip("/") + "/chat/completions"
        try:
            async with self._session.post(
                url, json=payload, headers=_make_http_headers(merged), timeout=merged["timeout_sec"]
            ) as response:
                body = await response.text()
                if response.status >= 400:
                    logger.warning(
                        "Tool recovery request refused", call_id=call_id, status=response.status, body_preview=body[:128]
                    )
                    return None
            data = json.loads(body)
            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                return None
            message = choices[0].get("message")
            if not isinstance(message, dict):
                return None
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError, AttributeError, RecursionError) as e:
            logger.warning("Tool recovery request failed", call_id=call_id, error=str(e) or type(e).__name__)
            return None
        tool_calls = message.get("tool_calls") or []
        if not isinstance(tool_calls, list) or not all(
            isinstance(tc, dict) and tc.get("type", "function") == "function"
            and isinstance(tc.get("function"), dict) for tc in tool_calls
        ):
            return None  # one malformed entry voids the whole answer
        calls = []
        for tc in tool_calls:
            function = tc["function"]
            arguments = function.get("arguments")
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments)
            calls.append({"name": function.get("name"), "arguments": arguments})
        return calls

    async def _ensure_session(self) -> None:
        if self._session and not self._session.closed:
            return
        factory = self._session_factory or aiohttp.ClientSession
        self._session = factory()

    def _compose_options(self, runtime_options: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        runtime_options = runtime_options or {}
        token_fields = ("max_completion_tokens", "max_tokens")
        token_options = next(
            (options for options in (runtime_options, self._pipeline_defaults)
             if any(field in options for field in token_fields)),
            {field: getattr(self._provider_defaults, field, None) for field in token_fields},
        )
        merged = {
            "api_key": runtime_options.get("api_key", self._pipeline_defaults.get("api_key", self._provider_defaults.api_key)),
            "organization": runtime_options.get("organization", self._pipeline_defaults.get("organization", self._provider_defaults.organization)),
            "project": runtime_options.get("project", self._pipeline_defaults.get("project", self._provider_defaults.project)),
            "tools_enabled": runtime_options.get(
                "tools_enabled",
                self._pipeline_defaults.get("tools_enabled", self._provider_defaults.tools_enabled),
            ),
            "chat_base_url": runtime_options.get(
                "chat_base_url",
                runtime_options.get(
                    "base_url",
                    self._pipeline_defaults.get("chat_base_url", self._pipeline_defaults.get("base_url", self._provider_defaults.chat_base_url)),
                ),
            ),
            "realtime_base_url": runtime_options.get(
                "realtime_base_url",
                self._pipeline_defaults.get("realtime_base_url", self._provider_defaults.realtime_base_url),
            ),
            "chat_model": runtime_options.get(
                "chat_model",
                runtime_options.get(
                    "model",
                    self._pipeline_defaults.get("chat_model", self._pipeline_defaults.get("model", self._provider_defaults.chat_model)),
                ),
            ),
            "realtime_model": runtime_options.get(
                "realtime_model",
                self._pipeline_defaults.get("realtime_model", self._provider_defaults.realtime_model),
            ),
            "modalities": runtime_options.get(
                "modalities",
                self._pipeline_defaults.get("modalities", self._provider_defaults.default_modalities or ["text"]),
            ),
            "system_prompt": runtime_options.get("system_prompt", self._pipeline_defaults.get("system_prompt")),
            "instructions": runtime_options.get("instructions", self._pipeline_defaults.get("instructions")),
            "temperature": runtime_options.get("temperature", self._pipeline_defaults.get("temperature", getattr(self._provider_defaults, "temperature", 0.7))),
            "max_tokens": token_options.get("max_tokens"),
            "max_completion_tokens": token_options.get("max_completion_tokens"),
            "reasoning_effort": runtime_options.get("reasoning_effort", self._pipeline_defaults.get("reasoning_effort", getattr(self._provider_defaults, "reasoning_effort", None))),
            "timeout_sec": float(runtime_options.get("timeout_sec", self._pipeline_defaults.get("timeout_sec", self._default_timeout))),
            "use_realtime": runtime_options.get("use_realtime", self._pipeline_defaults.get("use_realtime", False)),
            "prefill_prompt": runtime_options.get("prefill_prompt", self._pipeline_defaults.get("prefill_prompt", False)),
            "tools": runtime_options.get("tools", self._pipeline_defaults.get("tools", [])),
            "api_version": runtime_options.get(
                "api_version",
                self._pipeline_defaults.get("api_version", getattr(self._provider_defaults, "api_version", "ga")),
            ),
        }

        # If a pipeline swap left provider-specific LLM settings behind (e.g., Groq base_url + llama model),
        # ignore them and fall back to OpenAI defaults. This keeps modular providers interchangeable in pipelines.
        chat_base = str(merged.get("chat_base_url") or "")
        chat_model = str(merged.get("chat_model") or "")
        if _url_host(chat_base) == "api.groq.com" or chat_model.startswith("llama-") or "mixtral" in chat_model:
            logger.warning(
                "OpenAI LLM options look incompatible (likely from a previous provider); falling back to OpenAI defaults",
                component=self.component_key,
                requested_chat_base_url=chat_base,
                requested_chat_model=chat_model,
                fallback_chat_base_url=self._provider_defaults.chat_base_url,
                fallback_chat_model=self._provider_defaults.chat_model,
            )
            merged["chat_base_url"] = self._provider_defaults.chat_base_url
            merged["chat_model"] = self._provider_defaults.chat_model

        # Defaults belong to the effective model after pipeline/runtime
        # overrides, while explicit settings (including None) retain priority.
        explicit_effort = next((options["reasoning_effort"] for options in (runtime_options, self._pipeline_defaults)
                                if "reasoning_effort" in options), ...)
        if explicit_effort is ... and "reasoning_effort" in self._provider_defaults.model_fields_set:
            explicit_effort = self._provider_defaults.reasoning_effort
        if explicit_effort is ...:
            merged["reasoning_effort"] = (
                provider_default("openai", "reasoning_effort")
                if _url_host(merged["chat_base_url"]) == "api.openai.com" and merged["chat_model"] == provider_default("openai", "chat_model")
                else None
            )
        else:
            merged["reasoning_effort"] = explicit_effort

        # Fallback persona when missing
        try:
            sys_p = (merged.get("system_prompt") or "").strip()
        except Exception:
            sys_p = ""
        if not sys_p:
            try:
                merged["system_prompt"] = getattr(self._app_config.llm, "prompt", None)
            except Exception:
                merged["system_prompt"] = None
        try:
            instr = (merged.get("instructions") or "").strip()
        except Exception:
            instr = ""
        if not instr:
            try:
                merged["instructions"] = getattr(self._app_config.llm, "prompt", None)
            except Exception:
                merged["instructions"] = None
        return merged

    def _in_call_tool_schemas(self, merged: Dict[str, Any], tool_registry: Any = None) -> List[Dict[str, Any]]:
        """OpenAI schemas for the configured tools, leaving out tools that are not in-call."""
        tools_list = merged.get("tools")
        tool_schemas: List[Dict[str, Any]] = []
        call_tool_registry = self.tool_registry_or(tool_registry)
        if tools_list and isinstance(tools_list, list):
            for tool_name in tools_list:
                tool = call_tool_registry.get(tool_name)
                if tool and getattr(tool, "is_enabled", True):
                    try:
                        from src.tools.base import ToolPhase
                        if getattr(tool.definition, "phase", ToolPhase.IN_CALL) != ToolPhase.IN_CALL:
                            logger.warning("Skipping non-in-call tool in pipeline schema", tool=tool_name)
                            continue
                    except Exception:
                        pass
                    tool_schemas.append(tool.definition.to_openai_schema())
                else:
                    logger.warning("Tool not found in registry", tool=tool_name)
        return tool_schemas

    def _build_chat_payload(
        self, transcript: str, context: Dict[str, Any], merged: Dict[str, Any], has_tools: Optional[bool] = None
    ) -> Dict[str, Any]:
        # `merged["tools"]` can also list pre- and post-call tools, which are not sent.
        if has_tools is None:
            has_tools = bool(merged.get("tools"))
        messages = self._coalesce_messages(transcript, context, merged)
        payload: Dict[str, Any] = {
            "model": merged["chat_model"],
            "messages": messages,
        }
        model = str(merged["chat_model"]).lower()
        official_openai = _url_host(merged.get("chat_base_url", "")) == "api.openai.com"
        modern_openai = official_openai and model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))
        effort = merged.get("reasoning_effort")
        if modern_openai and model.startswith("gpt-6.2-"):
            if has_tools:
                raise ValueError("This OpenAI model requires the Responses API for tools; select gpt-6-luna or another Chat Completions tool-capable model")
            if effort == "none":
                raise ValueError("GPT-6.2 does not support reasoning_effort none; omit it or select a supported reasoning effort")
        # Luna supports function calls on Chat Completions only with reasoning off.
        if modern_openai and model.startswith("gpt-6-luna") and has_tools:
            effort = "none"
        if effort is not None and (modern_openai or not official_openai):
            payload["reasoning_effort"] = effort
        if merged.get("temperature") is not None and not modern_openai:
            payload["temperature"] = merged["temperature"]
        limit = merged.get("max_completion_tokens")
        if limit is None:
            limit = merged.get("max_tokens")
        if limit is not None:
            payload["max_completion_tokens" if modern_openai else "max_tokens"] = limit
        return payload

    def _coalesce_messages(self, transcript: str, context: Dict[str, Any], merged: Dict[str, Any]) -> list[Dict[str, str]]:
        messages = context.get("messages")
        if messages:
            return messages

        conversation = []
        system_prompt = merged.get("system_prompt") or context.get("system_prompt")
        if system_prompt:
            conversation.append({"role": "system", "content": system_prompt})

        prior = context.get("prior_messages") or []
        conversation.extend(prior)

        if transcript:
            conversation.append({"role": "user", "content": transcript})
        return conversation


# Milestone7: OpenAI audio.speech TTS Adapter ------------------------------------


class OpenAITTSAdapter(TTSComponent):
    """OpenAI TTS with Realtime synthesis and explicit legacy Speech API support."""

    wideband_output_format = {
        "encoding": "linear16",
        "sample_rate": 16000,
        "options": {"response_format": "pcm"},
    }

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: OpenAIProviderConfig,
        options: Optional[Dict[str, Any]] = None,
        *,
        session_factory: Optional[Callable[[], aiohttp.ClientSession]] = None,
    ):
        self.component_key = component_key
        self._app_config = app_config
        self._provider_defaults = provider_config
        self._pipeline_defaults = options or {}
        self._session_factory = session_factory
        self._session: Optional[aiohttp.ClientSession] = None
        self._realtime_tts = RealtimeTTSPool()
        self._chunk_size_ms = int(self._pipeline_defaults.get("chunk_size_ms", provider_config.chunk_size_ms))

    async def start(self) -> None:
        self._realtime_tts.start()
        logger.debug(
            "OpenAI TTS adapter initialized",
            component=self.component_key,
            default_model=self._provider_defaults.tts_model,
        )

    async def stop(self) -> None:
        await self._realtime_tts.stop()
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def open_call(self, call_id: str, options: Dict[str, Any]) -> None:
        await self._ensure_session()

    async def close_call(self, call_id: str) -> None:
        await self._realtime_tts.close_call(call_id)

    async def validate_connectivity(self, options: Dict[str, Any]) -> Dict[str, Any]:
        # The base validator expects URLs/credentials in the options dict. For OpenAI modular providers
        # those values typically live in provider defaults, so we validate using composed options.
        merged = self._compose_options(options or {})
        model = str(merged["tts_model"])
        if resolve_openai_tts_transport(merged["tts_model"], merged["tts_transport"]) != "realtime":
            binding_error = self._probe_key_binding_error(options, merged)
            if binding_error:
                return binding_error
            return await super().validate_connectivity(merged)
        if not merged["api_key"]:
            return {"healthy": False, "error": "No OpenAI Realtime TTS credential configured"}
        binding_error = self._probe_key_binding_error(options, merged, url_key="tts_realtime_base_url")
        if binding_error:
            return binding_error
        options = {**merged, "timeout_sec": min(merged["tts_realtime_timeout_sec"], 15.0)}
        try:
            await self._realtime_tts.validate_session(options)
        except (TimeoutError, ValueError, RuntimeError, OSError, websockets.exceptions.WebSocketException) as exc:
            error = (
                "OpenAI Realtime TTS model unavailable for the configured credential"
                if "model_not_found" in str(exc)
                else f"OpenAI Realtime TTS setup failed ({type(exc).__name__})"
            )
            return {"healthy": False, "error": error, "details": {"model": model}}
        return {"healthy": True, "details": {"model": model, "session_acknowledged": True}}

    async def synthesize(
        self,
        call_id: str,
        text: str,
        options: Dict[str, Any],
    ) -> AsyncIterator[bytes]:
        if not text:
            return  # Exit early - yields nothing (async generator)
            yield  # Unreachable but makes this an async generator
        await self._ensure_session()
        assert self._session

        merged = self._compose_options(options)
        api_key = merged.get("api_key")
        if not api_key:
            raise RuntimeError("OpenAI TTS requires an API key")

        # Normalize known cross-provider remnants before selecting the transport:
        # the configured fallback itself may now require Realtime.
        model = (merged.get("tts_model") or "").strip()
        if not model or "/" in model:
            fallback_model = (self._provider_defaults.tts_model or "tts-1").strip()
            logger.warning(
                "OpenAI TTS model looks invalid for OpenAI; falling back",
                call_id=call_id,
                requested_model=merged.get("tts_model"),
                fallback_model=fallback_model,
            )
            merged["tts_model"] = fallback_model

        voice = (merged.get("voice") or "").strip().lower()
        if voice in {
            "autumn",
            "diana",
            "hannah",
            "austin",
            "daniel",
            "troy",
            "fahad",
            "sultan",
            "lulwa",
            "noura",
        }:
            fallback_voice = (self._provider_defaults.voice or "alloy").strip().lower()
            logger.warning(
                "OpenAI TTS voice looks invalid for OpenAI; falling back",
                call_id=call_id,
                requested_voice=merged.get("voice"),
                fallback_voice=fallback_voice,
            )
            merged["voice"] = fallback_voice

        transport = resolve_openai_tts_transport(merged["tts_model"], merged["tts_transport"])
        if transport == "realtime":
            from ..utils.voice_catalog import OPENAI_GA_VOICES
            if merged["voice"] not in OPENAI_GA_VOICES:
                raise ValueError("Select a supported OpenAI Realtime voice for Realtime TTS")
            realtime_options = {**merged, "timeout_sec": merged["tts_realtime_timeout_sec"]}
            async for chunk in self._realtime_tts.synthesize(call_id, text, realtime_options):
                yield chunk
            return

        response_format = (merged.get("response_format") or "wav").strip().lower()
        if response_format not in {"wav", "pcm"}:
            logger.warning(
                "OpenAI TTS response_format not supported by engine; falling back to wav",
                call_id=call_id,
                requested_response_format=merged.get("response_format"),
            )
            response_format = "wav"
            merged["response_format"] = response_format

        headers = _make_http_headers(merged)
        url = merged["tts_base_url"]

        # Per OpenAI API spec (/v1/audio/speech), request field is `response_format` (not `format`).
        payload = {
            "model": merged["tts_model"],
            "input": text,
            "voice": merged["voice"],
            "response_format": response_format,
        }

        logger.info(
            "OpenAI TTS synthesis started",
            call_id=call_id,
            model=payload["model"],
            voice=payload["voice"],
            text_length=len(text),
        )
        logger.debug("OpenAI TTS text preview", call_id=call_id, text_preview=text[:64])

        async def _post_tts(req_payload: Dict[str, Any]) -> tuple[int, bytes, str]:
            async with self._session.post(url, json=req_payload, headers=headers, timeout=merged["timeout_sec"]) as resp:
                raw = await resp.read()
                body_text = raw.decode("utf-8", errors="ignore")
                return resp.status, raw, body_text

        status, data, body = await _post_tts(payload)
        if status >= 400:
            body_lower = (body or "").lower()
            if (
                status == 400 and "invalid model" in body_lower
                and payload.get("model") != "tts-1" and _speech_retry_available(url)
            ):
                logger.warning(
                    "OpenAI TTS model rejected; retrying with tts-1",
                    call_id=call_id,
                    requested_model=payload.get("model"),
                    status=status,
                    body_preview=body[:128],
                )
                retry_payload = {**payload, "model": "tts-1"}
                status, data, body = await _post_tts(retry_payload)

            # Voice enums can drift; if a pipeline swap left an invalid voice, retry with the provider default.
            fallback_voice = (self._provider_defaults.voice or "alloy")
            if status == 400 and "voice" in body_lower and "input should be" in body_lower and payload.get("voice") != fallback_voice:
                logger.warning(
                    "OpenAI TTS voice rejected; retrying with fallback voice",
                    call_id=call_id,
                    requested_voice=payload.get("voice"),
                    fallback_voice=fallback_voice,
                    status=status,
                    body_preview=body[:128],
                )
                retry_payload = {**payload, "voice": fallback_voice}
                status, data, body = await _post_tts(retry_payload)

            if status >= 400:
                logger.error(
                    "OpenAI TTS synthesis failed",
                    call_id=call_id,
                    status=status,
                    body_preview=(body or "")[:128],
                )
                raise RuntimeError(
                    f"OpenAI TTS request failed (status {status}): {(body or '')[:256]}"
                )

        audio_bytes = _decode_audio_payload(data)
        pcm_bytes, source_rate = self._decode_to_pcm16le(audio_bytes, merged)
        converted = self._convert_pcm(
            pcm_bytes,
            source_rate,
            merged["target_format"]["encoding"],
            merged["target_format"]["sample_rate"],
            merged["output_resampler"],
        )

        logger.info(
            "OpenAI TTS synthesis completed",
            call_id=call_id,
            output_bytes=len(converted),
            target_encoding=merged["target_format"]["encoding"],
            target_sample_rate=merged["target_format"]["sample_rate"],
        )

        chunk_ms = int(merged.get("chunk_size_ms", self._chunk_size_ms))
        for chunk in _chunk_audio(
            converted,
            merged["target_format"]["encoding"],
            merged["target_format"]["sample_rate"],
            chunk_ms,
        ):
            if chunk:
                yield chunk

    async def _ensure_session(self) -> None:
        if self._session and not self._session.closed:
            return
        factory = self._session_factory or aiohttp.ClientSession
        self._session = factory()

    def _compose_options(self, runtime_options: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        runtime_options = runtime_options or {}
        # Backward compatible: if older configs provide "source_format", allow it to override response_format
        # (only meaningful for "wav" or "pcm").
        source_defaults = self._pipeline_defaults.get("source_format", {})
        merged_source = {
            "encoding": runtime_options.get("source_format", {}).get("encoding", source_defaults.get("encoding")),
            "sample_rate": runtime_options.get("source_format", {}).get("sample_rate", source_defaults.get("sample_rate")),
        }

        format_defaults = self._pipeline_defaults.get("format", {})
        merged_target = {
            "encoding": runtime_options.get("format", {}).get(
                "encoding",
                format_defaults.get("encoding", self._provider_defaults.target_encoding),
            ),
            "sample_rate": int(
                runtime_options.get("format", {}).get(
                    "sample_rate",
                    format_defaults.get("sample_rate", self._provider_defaults.target_sample_rate_hz),
                )
            ),
        }

        merged = {
            "api_key": runtime_options.get("api_key", self._pipeline_defaults.get("api_key", self._provider_defaults.api_key)),
            "organization": runtime_options.get("organization", self._pipeline_defaults.get("organization", self._provider_defaults.organization)),
            "project": runtime_options.get("project", self._pipeline_defaults.get("project", self._provider_defaults.project)),
            "tts_base_url": runtime_options.get(
                "tts_base_url",
                runtime_options.get("base_url", self._pipeline_defaults.get("tts_base_url", self._pipeline_defaults.get("base_url", self._provider_defaults.tts_base_url))),
            ),
            "tts_model": runtime_options.get("model", runtime_options.get("tts_model", self._pipeline_defaults.get("model", self._pipeline_defaults.get("tts_model", self._provider_defaults.tts_model)))),
            "tts_transport": runtime_options.get("tts_transport", self._pipeline_defaults.get("tts_transport", getattr(self._provider_defaults, "tts_transport", "auto"))),
            "tts_realtime_base_url": runtime_options.get("tts_realtime_base_url", self._pipeline_defaults.get("tts_realtime_base_url", getattr(self._provider_defaults, "tts_realtime_base_url", "wss://api.openai.com/v1/realtime"))),
            "tts_realtime_timeout_sec": float(runtime_options.get("tts_realtime_timeout_sec", self._pipeline_defaults.get("tts_realtime_timeout_sec", self._provider_defaults.tts_realtime_timeout_sec))),
            "tts_instructions": runtime_options.get("tts_instructions", self._pipeline_defaults.get("tts_instructions", getattr(self._provider_defaults, "tts_instructions", None))),
            "voice": runtime_options.get("voice", self._pipeline_defaults.get("voice", self._provider_defaults.voice)),
            "chunk_size_ms": runtime_options.get("chunk_size_ms", self._pipeline_defaults.get("chunk_size_ms", self._provider_defaults.chunk_size_ms)),
            "timeout_sec": float(runtime_options.get("timeout_sec", self._pipeline_defaults.get("timeout_sec", self._provider_defaults.response_timeout_sec))),
            # OpenAI speech supports multiple formats; we only decode "wav" and "pcm" in the engine.
            "response_format": runtime_options.get(
                "response_format",
                self._pipeline_defaults.get(
                    "response_format",
                    merged_source.get("encoding") or getattr(self._provider_defaults, "tts_response_format", "wav"),
                ),
            ),
            "source_format": merged_source,
            "target_format": merged_target,
            "output_resampler": runtime_options.get(
                "output_resampler",
                self._pipeline_defaults.get(
                    "output_resampler", self._provider_defaults.output_resampler
                ),
            ),
        }
        route = {key: merged[key] for key in ("tts_model", "tts_transport", "tts_base_url")}
        model_selected = any(key in options for options in (runtime_options, self._pipeline_defaults) for key in ("model", "tts_model")) or "tts_model" in self._provider_defaults.model_fields_set
        if not model_selected:
            route.pop("tts_model")
        route = OpenAIProviderConfig(**route)
        merged["tts_model"] = route.tts_model
        merged["tts_transport"] = route.tts_transport
        merged["output_resampler"] = resolve_output_resampler_policy(
            provider_mode=merged.get("output_resampler")
        )[0]
        return merged

    @staticmethod
    def _decode_to_pcm16le(audio_bytes: bytes, merged: Dict[str, Any]) -> tuple[bytes, int]:
        if not audio_bytes:
            return b"", int(merged["target_format"]["sample_rate"])

        fmt = (merged.get("response_format") or "wav").lower()
        if fmt == "wav":
            if not (audio_bytes[:4] == b"RIFF" and b"WAVE" in audio_bytes[:32]):
                header = audio_bytes[:12]
                raise RuntimeError(
                    "Failed to decode OpenAI WAV payload: expected RIFF/WAVE header "
                    f"but received bytes starting with {header!r}. Ensure OpenAI TTS `response_format` is set to 'wav' "
                    "and is being sent as `response_format` in the request."
                )
            try:
                with wave.open(BytesIO(audio_bytes), "rb") as wf:
                    if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                        raise ValueError("Only mono PCM16 WAV is supported")
                    frames = wf.readframes(wf.getnframes())
                    return frames, int(wf.getframerate())
            except Exception as exc:
                raise RuntimeError(f"Failed to decode OpenAI WAV payload: {exc}") from exc
        if audio_bytes[:4] == b"RIFF" and b"WAVE" in audio_bytes[:32]:
            try:
                with wave.open(BytesIO(audio_bytes), "rb") as wf:
                    if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                        raise ValueError("Only mono PCM16 WAV is supported")
                    frames = wf.readframes(wf.getnframes())
                    return frames, int(wf.getframerate())
            except Exception as exc:
                raise RuntimeError(f"Failed to decode OpenAI WAV payload: {exc}") from exc

        if fmt == "pcm":
            sample_rate = (
                merged.get("source_format", {}).get("sample_rate")
                or merged.get("source_sample_rate_hz")
                or merged.get("pcm_sample_rate_hz")
            )
            if not sample_rate:
                sample_rate = 24000
            return audio_bytes, int(sample_rate)

        raise RuntimeError(f"OpenAI TTS response_format '{fmt}' is not supported (use 'wav' or 'pcm').")

    @staticmethod
    def _convert_pcm(
        pcm_bytes: bytes,
        source_rate: int,
        target_encoding: str,
        target_rate: int,
        output_resampler: str = "linear",
    ) -> bytes:
        if not pcm_bytes:
            return b""
        if int(source_rate) != int(target_rate):
            pcm_bytes, _ = resample_audio(
                pcm_bytes,
                int(source_rate),
                int(target_rate),
                mode=output_resampler,
            )
        return convert_pcm16le_to_target_format(pcm_bytes, target_encoding)


__all__ = [
    "OpenAISTTAdapter",
    "OpenAILLMAdapter",
    "OpenAITTSAdapter",
]

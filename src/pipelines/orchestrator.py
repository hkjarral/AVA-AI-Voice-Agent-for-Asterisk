"""
Modular pipeline orchestrator and placeholder component adapters.

This module introduces the PipelineOrchestrator that resolves STT/LLM/TTS
component adapters per configured pipeline. Components that are not yet
implemented are represented by placeholder adapters that transparently raise
NotImplementedError when invoked. Phase 4 will replace these placeholders.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from ..config import (
    AppConfig,
    PipelineEntry,
    AzureSTTProviderConfig,
    AzureTTSProviderConfig,
    CambAiProviderConfig,
    FishAudioProviderConfig,
    DeepgramProviderConfig,
    ElevenLabsProviderConfig,
    GoogleProviderConfig,
    GroqSTTProviderConfig,
    GroqTTSProviderConfig,
    LocalProviderConfig,
    MiniMaxLLMProviderConfig,
    OpenAIProviderConfig,
    TelnyxLLMProviderConfig,
    provider_settings_payload,
)
from ..logging_config import get_logger
from ..config.provider_instances import resolve_secret_value
from .base import Component, STTComponent, LLMComponent, LLMResponse, TTSComponent
from .deepgram import DeepgramSTTAdapter, DeepgramTTSAdapter
from .deepgram_flux import DeepgramFluxSTTAdapter
from .elevenlabs import ElevenLabsTTSAdapter
from .google import GoogleLLMAdapter, GoogleSTTAdapter, GoogleTTSAdapter
from .local import LocalLLMAdapter, LocalSTTAdapter, LocalTTSAdapter
from .ollama import OllamaLLMAdapter
from .openai import OpenAISTTAdapter, OpenAILLMAdapter, OpenAITTSAdapter
from .groq import GroqSTTAdapter, GroqTTSAdapter
from .minimax import MiniMaxLLMAdapter
from .telnyx import TelnyxLLMAdapter
from .azure import AzureSTTFastAdapter, AzureSTTRealtimeAdapter, AzureTTSAdapter
from .cambai import CambAiTTSAdapter
from .fish_audio import FishAudioTTSAdapter

logger = get_logger(__name__)

ComponentFactory = Callable[[str, Dict[str, Any]], Component]
_PLACEHOLDER_FACTORY_ATTR = "_ava_placeholder_role"
_ONE_SHOT_CLEANUP_STEP_TIMEOUT_SEC = 2.0


class PipelineOrchestratorError(Exception):
    """Raised when the pipeline orchestrator cannot resolve components."""


class PipelineSynthesisError(PipelineOrchestratorError):
    """Raised when a one-shot TTS job is rejected or returns no audio."""


@dataclass
class PipelineResolution:
    """Snapshot of the STT/LLM/TTS adapters assigned to a call."""
    call_id: str
    pipeline_name: str
    stt_key: str
    stt_adapter: STTComponent
    stt_options: Dict[str, Any]
    llm_key: str
    llm_adapter: LLMComponent
    llm_options: Dict[str, Any]
    tts_key: str
    tts_adapter: TTSComponent
    tts_options: Dict[str, Any]
    primary_provider: Optional[str] = None
    prepared: bool = False

    def component_summary(self) -> Dict[str, str]:
        return {
            "stt": self.stt_key,
            "llm": self.llm_key,
            "tts": self.tts_key,
        }

    def options_summary(self) -> Dict[str, Dict[str, Any]]:
        return {
            "stt": self.stt_options,
            "llm": self.llm_options,
            "tts": self.tts_options,
        }


class _PlaceholderBase:
    """Shared helper for placeholder adapters."""

    def __init__(self, component_key: str, options: Optional[Dict[str, Any]] = None):
        self.component_key = component_key
        self.options = options or {}

    def __repr__(self) -> str:
        return f"<PlaceholderComponent key={self.component_key}>"


class PlaceholderSTTAdapter(STTComponent, _PlaceholderBase):
    """Placeholder STT adapter awaiting concrete implementation."""

    def __init__(self, component_key: str, options: Optional[Dict[str, Any]] = None):
        _PlaceholderBase.__init__(self, component_key, options)

    async def transcribe(
        self,
        call_id: str,
        audio_pcm16: bytes,
        sample_rate_hz: int,
        options: Dict[str, Any],
    ) -> str:
        raise NotImplementedError(
            f"Placeholder STT adapter '{self.component_key}' is not implemented yet."
        )


class PlaceholderLLMAdapter(LLMComponent, _PlaceholderBase):
    """Placeholder LLM adapter awaiting concrete implementation."""

    def __init__(self, component_key: str, options: Optional[Dict[str, Any]] = None):
        _PlaceholderBase.__init__(self, component_key, options)

    async def generate(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
    ) -> str:
        raise NotImplementedError(
            f"Placeholder LLM adapter '{self.component_key}' is not implemented yet."
        )


class PlaceholderTTSAdapter(TTSComponent, _PlaceholderBase):
    """Placeholder TTS adapter awaiting concrete implementation."""

    def __init__(self, component_key: str, options: Optional[Dict[str, Any]] = None):
        _PlaceholderBase.__init__(self, component_key, options)

    async def synthesize(
        self,
        call_id: str,
        text: str,
        options: Dict[str, Any],
    ):
        raise NotImplementedError(
            f"Placeholder TTS adapter '{self.component_key}' is not implemented yet."
        )


_PLACEHOLDER_CLASS_BY_ROLE: Dict[str, Callable[[str, Dict[str, Any]], Component]] = {
    "stt": PlaceholderSTTAdapter,
    "llm": PlaceholderLLMAdapter,
    "tts": PlaceholderTTSAdapter,
}


def _extract_role(component_key: str) -> str:
    """Extract the role (stt, llm, tts) from a component key like 'local_stt' or 'openai_llm'."""
    parts = component_key.rsplit("_", 1)
    if len(parts) != 2 or parts[1] not in ("stt", "llm", "tts"):
        raise PipelineOrchestratorError(
            f"Invalid component key '{component_key}'. "
            f"Expected format: '<provider>_<role>' where role is 'stt', 'llm', or 'tts'. "
            f"Example: 'local_stt', 'openai_llm', 'deepgram_tts'"
        )
    return parts[1]


def _extract_provider(component_key: str) -> Optional[str]:
    parts = component_key.rsplit("_", 1)
    if len(parts) != 2:
        return None
    return parts[0]


def _make_placeholder_factory(role: str) -> ComponentFactory:
    adapter_cls = _PLACEHOLDER_CLASS_BY_ROLE.get(role)
    if adapter_cls is None:
        raise PipelineOrchestratorError(f"No placeholder adapter registered for role '{role}'")

    def factory(component_key: str, options: Dict[str, Any]) -> Component:
        return adapter_cls(component_key, options)

    setattr(factory, _PLACEHOLDER_FACTORY_ATTR, role)
    return factory


# One-shot synthesis always returns telephony audio. Adapters read the output
# format from different option shapes: ``format`` (most adapters),
# ``target_format`` (Google; also ElevenLabs, CambAI, Fish Audio) and the flat
# ``target_encoding``/``target_sample_rate_hz`` (Azure, local). Set them all.
_ONE_SHOT_TTS_ENCODING = "mulaw"
_ONE_SHOT_TTS_SAMPLE_RATE_HZ = 8000

# Runtime option names for a generic ``voice`` and ``language`` per adapter.
# ``None`` means the adapter has no runtime option for that field.
_TTS_VOICE_LANGUAGE_KEYS: Tuple[Tuple[type, Optional[str], Optional[str]], ...] = (
    (GoogleTTSAdapter, "voice", "language_code"),
    (OpenAITTSAdapter, "voice", None),
    (GroqTTSAdapter, "voice", None),
    (ElevenLabsTTSAdapter, "voice_id", None),
    (CambAiTTSAdapter, "voice_id", "language"),
    (AzureTTSAdapter, "voice_name", "language"),
    (FishAudioTTSAdapter, "reference_id", None),
    # Deepgram Aura voices are model ids; the request uses ``model`` first.
    (DeepgramTTSAdapter, "model", "language"),
)


def _tts_voice_language_options(
    component: Component, options: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Map a generic ``voice``/``language`` to the adapter's own option names.

    Adapters not listed receive ``voice`` and ``language`` unchanged. Every
    other key in ``options`` is ignored, so a caller cannot override the
    forced output format.
    """
    source = options if isinstance(options, dict) else {}
    voice = str(source.get("voice") or "").strip()
    language = str(source.get("language") or "").strip()
    voice_key: Optional[str] = "voice"
    language_key: Optional[str] = "language"
    for adapter_cls, mapped_voice, mapped_language in _TTS_VOICE_LANGUAGE_KEYS:
        if isinstance(component, adapter_cls):
            voice_key, language_key = mapped_voice, mapped_language
            break
    mapped: Dict[str, Any] = {}
    if voice and voice_key:
        mapped[voice_key] = voice
    if language and language_key:
        mapped[language_key] = language
    return mapped


def _build_default_registry() -> Dict[str, ComponentFactory]:
    registry: Dict[str, ComponentFactory] = {}
    default_providers = (
        "local",
        "deepgram",
        "openai",
        "openai_realtime",
        "google",
        "elevenlabs",
    )

    for provider in default_providers:
        for role in ("stt", "llm", "tts"):
            key = f"{provider}_{role}"
            registry[key] = _make_placeholder_factory(role)

    for role in ("stt", "llm", "tts"):
        registry[f"*_{role}"] = _make_placeholder_factory(role)

    return registry


DEFAULT_COMPONENT_REGISTRY = _build_default_registry()


def selected_pipeline_name(requested, active, pipelines, invalid=()):
    """Preserve the configured default and first usable fallback in definition order."""
    return requested or active or next((name for name in pipelines if name not in invalid), None)


class PipelineOrchestrator:
    """Resolve STT/LLM/TTS adapters for calls based on pipeline config."""

    def __init__(
        self,
        config: AppConfig,
        *,
        registry: Optional[Dict[str, ComponentFactory]] = None,
    ):
        self.config = config
        self._injected_registry = dict(registry or {})
        self._registry: Dict[str, ComponentFactory] = dict(DEFAULT_COMPONENT_REGISTRY)
        if registry:
            self._registry.update(registry)

        self._local_component_configs = self._hydrate_local_component_configs()
        self._deepgram_provider_config: Optional[DeepgramProviderConfig] = self._hydrate_deepgram_config()
        self._openai_component_configs = self._hydrate_openai_component_configs()
        self._telnyx_llm_provider_config: Optional[TelnyxLLMProviderConfig] = self._hydrate_telnyx_llm_config()
        self._minimax_llm_provider_config: Optional[MiniMaxLLMProviderConfig] = self._hydrate_minimax_llm_config()
        self._google_provider_config: Optional[GoogleProviderConfig] = self._hydrate_google_config()
        self._elevenlabs_provider_config: Optional[ElevenLabsProviderConfig] = self._hydrate_elevenlabs_config()
        self._cambai_provider_config: Optional[CambAiProviderConfig] = self._hydrate_cambai_config()
        self._fishaudio_component_configs = self._hydrate_fishaudio_component_configs()
        self._groq_stt_provider_config: Optional[GroqSTTProviderConfig] = self._hydrate_groq_stt_config()
        self._groq_tts_provider_config: Optional[GroqTTSProviderConfig] = self._hydrate_groq_tts_config()
        self._azure_stt_provider_config: Optional[AzureSTTProviderConfig] = self._hydrate_azure_stt_config()
        self._azure_tts_provider_config: Optional[AzureTTSProviderConfig] = self._hydrate_azure_tts_config()
        self._register_builtin_factories()

        self._assignments: Dict[str, PipelineResolution] = {}
        self._started: bool = False
        self._enabled: bool = bool(getattr(config, "pipelines", {}) or {})
        self._active_pipeline_name: Optional[str] = getattr(config, "active_pipeline", None)
        self._invalid_pipelines: Dict[str, str] = {}
        self._pipeline_validation_results: Dict[str, Dict[str, Any]] = {}
        self._background_nonlocal_factories = set()

    @property
    def started(self) -> bool:
        return self._started

    @property
    def enabled(self) -> bool:
        return self._enabled

    def pipeline_status(self) -> Dict[str, Dict[str, Any]]:
        """Return readiness details for every configured pipeline."""
        pipelines = getattr(self.config, "pipelines", {}) or {}
        status: Dict[str, Dict[str, Any]] = {}
        for name in pipelines:
            if name in self._invalid_pipelines:
                status[name] = {
                    "valid": False,
                    "healthy": False,
                    "error": self._invalid_pipelines[name],
                    "failures": [],
                }
                continue
            result = self._pipeline_validation_results.get(name, {})
            status[name] = {
                "valid": True,
                "healthy": bool(result.get("healthy", False)),
                "uses_builtin_llm": result.get("uses_builtin_llm"),
                "error": None,
                "failures": list(result.get("failures", [])),
            }
        return status

    def is_pipeline_ready(self, pipeline_name: Optional[str]) -> bool:
        if not pipeline_name or not self._started:
            return False
        details = self.pipeline_status().get(pipeline_name)
        return bool(details and details.get("valid") and details.get("healthy"))

    @staticmethod
    def _uses_local_component(entry: PipelineEntry) -> bool:
        return any(
            str(component or "").startswith("local_")
            for component in (entry.stt, entry.llm, entry.tts)
        )

    @staticmethod
    async def _validate_disposable_adapter(adapter: Component, options: Dict[str, Any]) -> Dict[str, Any]:
        """Startup and recovery probes own their temporary adapter, even on cancellation."""
        try:
            return await adapter.validate_connectivity(options)
        finally:
            stop = getattr(adapter, "stop", None)
            if callable(stop):
                try:
                    await stop()
                except Exception as exc:
                    logger.warning("Pipeline probe cleanup failed", error_type=type(exc).__name__)

    async def refresh_unhealthy_local_pipelines(self) -> int:
        """Refresh local connectivity, including previously successful checks.

        Preserve retry of failed cloud stages for mixed routes that already
        retried at startup. Never replay a successful cloud check.
        """
        if not self._started:
            return 0

        pipelines = getattr(self.config, "pipelines", {}) or {}
        remaining = 0
        nonlocal_factories = set()
        endpoint_results = {}  # One bounded handshake per effective URL per pass.
        for name, entry in pipelines.items():
            if name in self._invalid_pipelines:
                continue
            current = self._pipeline_validation_results.get(name)
            if current is None:
                continue  # Never infer cloud success without its startup observation.
            uses_builtin_llm = current.get("uses_builtin_llm")
            local_adapters = {}
            failed_cloud = {}
            retry_roles = {f.get("component") for f in current.get("failures", [])} if self._uses_local_component(entry) else set()
            build_failures = []
            for role in ("stt", "llm", "tts"):
                key = getattr(entry, role)
                options = dict((getattr(entry, "options", None) or {}).get(role, {}))
                factory = self._registry.get(key)
                identity = (key, id(factory), repr(options))
                if (role not in retry_roles and factory is not None
                        and (identity in self._background_nonlocal_factories or identity in nonlocal_factories)):
                    nonlocal_factories.add(identity)
                    if role == "llm":
                        uses_builtin_llm = False
                    continue
                try:
                    adapter = self._build_component(key, options)
                except Exception as exc:
                    if role == "llm":
                        uses_builtin_llm = None
                    build_failures.append(dict(component=role, key=key,
                                               error=f"Component unavailable: {type(exc).__name__}", details={}))
                    continue
                if role == "llm":
                    uses_builtin_llm = isinstance(adapter, LocalLLMAdapter)
                if isinstance(adapter, (LocalSTTAdapter, LocalLLMAdapter, LocalTTSAdapter)):
                    local_adapters[role] = (key, options, adapter)
                else:
                    if role in retry_roles:
                        failed_cloud[role] = (adapter, options)
                    if factory is not None:
                        nonlocal_factories.add(identity)
            if not local_adapters and not build_failures and not failed_cloud:
                current["uses_builtin_llm"] = uses_builtin_llm
                continue
            replaced_roles = set(local_adapters) | {failure["component"] for failure in build_failures}
            failures = [failure for failure in current.get("failures", [])
                        if failure.get("component") not in replaced_roles]
            failures.extend(build_failures)
            for role, (key, options, adapter) in local_adapters.items():
                try:
                    effective = adapter._compose_options(options)
                    url = effective["ws_url"]
                    if url not in endpoint_results:
                        try:
                            endpoint_results[url] = await asyncio.wait_for(
                                adapter._test_websocket_connection(url), timeout=5.0)
                        except Exception as exc:
                            endpoint_results[url] = dict(healthy=False, error=f"Local connectivity check failed: {type(exc).__name__}")
                    result = endpoint_results[url]
                    if not result.get("healthy"):
                        failures.append(dict(component=role, key=key, error=result.get("error"), details={}))
                except Exception as exc:
                    failures.append(dict(component=role, key=key, error=f"Local connectivity check failed: {type(exc).__name__}", details={}))
            # Keep the original failure until the exact failed stage recovers.
            # Do not spend cloud requests while a local dependency is down.
            if failed_cloud and not any(f.get("component") in replaced_roles for f in failures):
                for role, (adapter, options) in failed_cloud.items():
                    try:
                        # Preserve the adapter's own startup validation deadline.
                        result = await self._validate_disposable_adapter(adapter, options)
                        if result.get("healthy") is True:
                            failures = [f for f in failures if f.get("component") != role]
                    except Exception:
                        logger.debug("Pipeline stage retry failed", pipeline=name, component=role)
            self._pipeline_validation_results[name] = dict(
                healthy=not failures, failures=failures, uses_builtin_llm=uses_builtin_llm)
            if not self._pipeline_validation_results.get(name, {}).get("healthy", False):
                remaining += 1
        self._background_nonlocal_factories = nonlocal_factories
        return remaining

    async def start(self) -> None:
        if not self.enabled:
            logger.info("Pipeline orchestrator disabled - no pipelines configured.")
            return

        pipelines = getattr(self.config, "pipelines", {}) or {}

        # Phase 1: Validate pipeline component resolution (and refuse placeholders).
        self._invalid_pipelines = {}
        for name, entry in pipelines.items():
            try:
                self._validate_pipeline_entry(name, entry)
            except PipelineOrchestratorError as exc:
                self._invalid_pipelines[name] = str(exc)
                logger.error(
                    "Pipeline is invalid and will be unavailable",
                    pipeline=name,
                    error=str(exc),
                )

        valid_pipelines = {k: v for k, v in pipelines.items() if k not in self._invalid_pipelines}
        if not valid_pipelines:
            details = "; ".join([f"{name}: {err}" for name, err in self._invalid_pipelines.items()])
            raise PipelineOrchestratorError(f"No valid pipelines available. Fix pipeline configuration. Details: {details}")

        # Never silently substitute an explicitly configured provider stack.
        if self._active_pipeline_name and self._active_pipeline_name in self._invalid_pipelines:
            logger.error(
                "Active pipeline is invalid and will not be substituted",
                requested_pipeline=self._active_pipeline_name,
                error=self._invalid_pipelines.get(self._active_pipeline_name),
            )

        # Phase 2: Validate connectivity for valid pipelines
        validation_results: Dict[str, Dict[str, Any]] = {}
        for name, entry in valid_pipelines.items():
            validation_results[name] = await self._validate_pipeline_connectivity(name, entry)
        self._pipeline_validation_results = validation_results
        
        # Check if active pipeline is healthy
        # NOTE: Validation failures should NOT disable the pipeline - it may still work!
        # Local providers can fail validation if ws://127.0.0.1 isn't reachable during startup
        # but work fine at runtime via Docker networking (ws://local_ai_server:8765)
        active_healthy = True
        if self._active_pipeline_name:
            active_result = validation_results.get(self._active_pipeline_name, {})
            active_healthy = active_result.get("healthy", False)
            if not active_healthy:
                logger.warning(
                    "Active pipeline validation FAILED - pipeline will still be available (may work at runtime)",
                    pipeline=self._active_pipeline_name,
                    failures=active_result.get("failures", []),
                )
                # DON'T disable: self._active_pipeline_name = None
                # Local pipelines may fail validation but work at runtime
        
        # Log summary
        healthy_count = sum(1 for r in validation_results.values() if r.get("healthy"))
        unhealthy_count = len(validation_results) - healthy_count
        
        self._started = True
        logger.info(
            "Pipeline orchestrator initialized",
            active_pipeline=self._active_pipeline_name,
            pipeline_count=len(valid_pipelines),
            invalid_pipelines=len(self._invalid_pipelines),
            healthy_pipelines=healthy_count,
            unhealthy_pipelines=unhealthy_count,
        )

    async def stop(self) -> None:
        if not self._started:
            return

        for call_id in list(self._assignments.keys()):
            await self.release_pipeline(call_id)

        self._started = False
        logger.info("Pipeline orchestrator stopped", remaining_assignments=len(self._assignments))

    def get_pipeline(
        self,
        call_id: str,
        pipeline_name: Optional[str] = None,
    ) -> Optional[PipelineResolution]:
        if not self.enabled:
            return None
        if not self._started:
            logger.debug("Pipeline orchestrator requested before start; skipping resolution", call_id=call_id)
            return None

        if call_id in self._assignments:
            return self._assignments[call_id]

        pipelines = getattr(self.config, "pipelines", {}) or {}
        selected_name = selected_pipeline_name(pipeline_name, self._active_pipeline_name,
                                              pipelines, self._invalid_pipelines)
        if not selected_name:
            logger.error("No valid pipelines available to assign", call_id=call_id)
            return None
        if selected_name in self._invalid_pipelines:
            raise PipelineOrchestratorError(
                f"Requested pipeline '{selected_name}' is invalid: "
                f"{self._invalid_pipelines[selected_name]}"
            )

        entry = pipelines.get(selected_name)
        if entry is None:
            raise PipelineOrchestratorError(
                f"Requested pipeline '{selected_name}' was not found in configuration"
            )

        resolution = self._build_resolution(call_id, selected_name, entry)
        self._assignments[call_id] = resolution
        return resolution

    async def release_pipeline(self, call_id: str) -> None:
        resolution = self._assignments.pop(call_id, None)
        if not resolution:
            return

        for adapter in (resolution.stt_adapter, resolution.llm_adapter, resolution.tts_adapter):
            await self._shutdown_component(adapter, call_id)

    async def generate_once(
        self,
        *,
        component_key: str,
        call_id: str,
        transcript: str,
        system_prompt: str,
        max_words: int,
        timeout_sec: float,
    ) -> tuple[str, str]:
        """Run an isolated text-generation job with one configured LLM.

        Provider configuration supplies only the selected component's
        credentials, endpoint, and model.  The job owns its prompt, tools,
        sampling, token, and timeout settings; it must never inherit the live
        agent persona.  The component is isolated from live call pipeline state
        and is always closed. Unknown, disabled, or credential-less components
        fail instead of resolving to the wildcard placeholder or another
        provider.
        """
        if _extract_role(component_key) != "llm":
            raise PipelineOrchestratorError(
                f"Summary provider '{component_key}' is not an LLM component"
            )
        if self._provider_explicitly_disabled(component_key):
            raise PipelineOrchestratorError(
                f"Summary provider '{component_key}' is disabled"
            )
        factory = self._resolve_factory(component_key)
        if getattr(factory, _PLACEHOLDER_FACTORY_ATTR, None):
            raise PipelineOrchestratorError(
                f"Summary provider '{component_key}' is unavailable or not configured"
            )

        # Reasoning-capable OpenAI-compatible models may consume completion
        # tokens internally before emitting visible summary text. Keep a
        # modest floor so low word limits do not produce an empty response;
        # the requested word cap remains explicit in the summary prompt.
        max_tokens = max(256, min(4096, int(max_words) * 3))
        options: Dict[str, Any] = {
            "tools": [],
            # Adapters compose runtime options before request context. Pass the
            # job prompt through both supported prompt keys so provider/global
            # agent defaults cannot shadow the post-call summary instructions.
            "system_prompt": system_prompt,
            "instructions": system_prompt,
            "temperature": 0.3,
            "max_tokens": max_tokens,
            "max_output_tokens": max_tokens,
            "timeout_sec": timeout_sec,
            "response_timeout_sec": timeout_sec,
            "request_timeout_sec": timeout_sec,
        }
        component = self._build_component(component_key, options)
        if not isinstance(component, LLMComponent):
            raise PipelineOrchestratorError(
                f"Summary provider '{component_key}' did not resolve to an LLM"
            )

        if isinstance(component, GoogleLLMAdapter):
            options.update(component.summary_options(max_tokens))

        try:
            await component.start()
            await component.open_call(call_id, options)
            response = await component.generate(
                call_id,
                transcript,
                {
                    "system_prompt": system_prompt,
                    "prior_messages": [],
                },
                options,
            )
            text = response.text if isinstance(response, LLMResponse) else str(response or "")
            return text.strip(), self._configured_llm_model(component_key)
        finally:
            await self._shutdown_component(component, call_id)

    async def synthesize_once(
        self,
        component_key: str,
        *,
        call_id: str,
        text: str,
        options: Optional[Dict[str, Any]] = None,
        timeout_sec: float,
    ) -> bytes:
        """Synthesize one utterance as mu-law 8 kHz with one configured TTS.

        Like ``generate_once``, the job uses only the selected component's
        provider configuration and is isolated from live call pipelines.
        Unknown, disabled, placeholder and non-TTS components are rejected
        instead of resolving to another provider. ``options`` may carry a
        generic ``voice`` and ``language``, mapped to the adapter's own option
        names. Synthesis is bounded by ``timeout_sec``. Closing and stopping
        each have a separate bounded budget and finish before the job returns
        or propagates cancellation. An empty result is an error.
        """
        try:
            role = _extract_role(component_key)
        except PipelineOrchestratorError:
            role = ""
        if role != "tts":
            raise PipelineSynthesisError(f"TTS provider '{component_key}' is not a TTS component")
        if self._provider_explicitly_disabled(component_key):
            raise PipelineSynthesisError(f"TTS provider '{component_key}' is disabled")
        try:
            factory = self._resolve_factory(component_key)
        except PipelineOrchestratorError:
            factory = None
        if factory is None or getattr(factory, _PLACEHOLDER_FACTORY_ATTR, None):
            raise PipelineSynthesisError(
                f"TTS provider '{component_key}' is unavailable or not configured"
            )
        if not str(text or "").strip():
            raise PipelineSynthesisError("Nothing to synthesize")

        timeout = max(0.1, float(timeout_sec))
        job_options: Dict[str, Any] = {
            "format": {"encoding": _ONE_SHOT_TTS_ENCODING, "sample_rate": _ONE_SHOT_TTS_SAMPLE_RATE_HZ},
            "target_format": {"encoding": _ONE_SHOT_TTS_ENCODING, "sample_rate": _ONE_SHOT_TTS_SAMPLE_RATE_HZ},
            "target_encoding": _ONE_SHOT_TTS_ENCODING,
            "target_sample_rate_hz": _ONE_SHOT_TTS_SAMPLE_RATE_HZ,
            # Google/OpenAI read timeout_sec, Azure/Groq request_timeout_sec,
            # local response_timeout_sec; the others are bounded below.
            "timeout_sec": timeout,
            "request_timeout_sec": timeout,
            "response_timeout_sec": timeout,
        }
        component = factory(component_key, dict(job_options))
        if not isinstance(component, TTSComponent):
            raise PipelineSynthesisError(
                f"TTS provider '{component_key}' did not resolve to a TTS component"
            )
        job_options.update(_tts_voice_language_options(component, options))

        async def _run() -> bytes:
            await component.start()
            await component.open_call(call_id, job_options)
            chunks = []
            async for chunk in component.synthesize(call_id, text, job_options):
                if chunk:
                    chunks.append(bytes(chunk))
            return b"".join(chunks)

        try:
            audio = await asyncio.wait_for(_run(), timeout=timeout)
        finally:
            # Own and drain cleanup independently of the caller's cancellation.
            # Keep a strong reference and await completion even if cancelled
            # again; no detached cleanup tasks survive this job.
            cleanup = asyncio.create_task(self._shutdown_one_shot_component(component, call_id))
            cancelled = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    cancelled = True
            cleanup.result()
            if cancelled:
                raise asyncio.CancelledError
        if not audio:
            raise PipelineSynthesisError(f"TTS provider '{component_key}' returned no audio")
        return audio

    async def _shutdown_one_shot_component(self, component: Component, call_id: str) -> None:
        """Close a one-shot component, logging failures by exception class only.

        Provider SDK errors can carry request URLs or credentials, so unlike
        ``_shutdown_component`` this never logs exception text or tracebacks.
        """
        component_key = getattr(component, "component_key", type(component).__name__)
        for step, args in (("close_call", (call_id,)), ("stop", ())):
            try:
                await asyncio.wait_for(
                    getattr(component, step)(*args), timeout=_ONE_SHOT_CLEANUP_STEP_TIMEOUT_SEC
                )
            except NotImplementedError:
                pass
            except (Exception, asyncio.CancelledError) as exc:
                # A failed/timed-out close must never skip stop. Adapters must
                # honor cancellation at their own cleanup deadline.
                logger.warning(
                    "One-shot pipeline component shutdown failed",
                    call_id=call_id,
                    component_key=component_key,
                    step=step,
                    error_type=exc.__class__.__name__,
                )

    def _provider_explicitly_disabled(self, component_key: str) -> bool:
        providers = getattr(self.config, "providers", {}) or {}
        if not isinstance(providers, dict):
            return False
        for key in (component_key, _extract_provider(component_key)):
            if not key or key not in providers:
                continue
            provider_cfg = providers.get(key)
            if isinstance(provider_cfg, dict):
                return provider_cfg.get("enabled") is False
            if getattr(provider_cfg, "enabled", None) is False:
                return True
        return False

    def _configured_llm_model(self, component_key: str) -> str:
        providers = getattr(self.config, "providers", {}) or {}
        provider_cfg: Any = None
        for key in (component_key, _extract_provider(component_key)):
            if key and providers.get(key) is not None:
                provider_cfg = providers.get(key)
                break

        if isinstance(provider_cfg, dict):
            payload = provider_cfg
        else:
            dump = getattr(provider_cfg, "model_dump", None)
            payload = dump() if callable(dump) else {}

        configured = payload.get("chat_model") or payload.get("llm_model") or payload.get("model")
        if configured:
            return str(configured)

        if isinstance(provider_cfg, OpenAIProviderConfig):
            kind = "openai"
        elif isinstance(provider_cfg, GoogleProviderConfig):
            kind = "google"
        elif isinstance(provider_cfg, TelnyxLLMProviderConfig):
            kind = "telnyx"
        elif isinstance(provider_cfg, MiniMaxLLMProviderConfig):
            kind = "minimax"
        elif isinstance(provider_cfg, LocalProviderConfig):
            kind = "local"
        else:
            kind = str(payload.get("type") or _extract_provider(component_key) or "").lower()

        defaults = {
            "openai": OpenAIProviderConfig().chat_model,
            "google": GoogleProviderConfig().llm_model,
            "telnyx": TelnyxLLMProviderConfig().chat_model,
            "telenyx": TelnyxLLMProviderConfig().chat_model,
            "minimax": MiniMaxLLMProviderConfig().chat_model,
            "ollama": "llama3.2",
        }
        return defaults.get(kind, "")

    def register_factory(self, component_key: str, factory: ComponentFactory) -> None:
        self._registry[component_key] = factory

    def _hydrate_local_config(
        self,
        raw_config: Any = None,
        *,
        component_key: str = "local",
    ) -> Optional[LocalProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        if raw_config is None:
            raw_config = providers.get(component_key)
        if not raw_config:
            return None
        if isinstance(raw_config, LocalProviderConfig):
            cfg = raw_config
        elif isinstance(raw_config, dict):
            enabled = raw_config.get("enabled", True)
            if not enabled:
                logger.debug("Local pipeline component disabled", component=component_key)
                return None
            try:
                cfg = LocalProviderConfig(**raw_config)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Local provider config for pipelines",
                    component=component_key,
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported Local provider config type for pipelines",
                component=component_key,
                config_type=type(raw_config).__name__,
            )
            return None

        if not cfg.enabled:
            logger.debug("Local provider disabled after hydration")
            return None

        return cfg

    def _hydrate_local_component_configs(self) -> Dict[str, LocalProviderConfig]:
        """Hydrate each local role independently, falling back to providers.local."""
        providers = getattr(self.config, "providers", {}) or {}
        base = self._hydrate_local_config(providers.get("local"), component_key="local")
        configs: Dict[str, LocalProviderConfig] = {}
        for role in ("stt", "llm", "tts"):
            key = f"local_{role}"
            if key in providers:
                config = self._hydrate_local_config(providers.get(key), component_key=key)
            else:
                config = base
            if config is not None:
                configs[key] = config
        return configs

    def _hydrate_deepgram_config(self) -> Optional[DeepgramProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("deepgram")
        if not raw_config:
            return None
        if isinstance(raw_config, DeepgramProviderConfig):
            return raw_config
        if isinstance(raw_config, dict):
            try:
                return DeepgramProviderConfig(**raw_config)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Deepgram provider config for pipelines",
                    error=str(exc),
                )
                return None
        logger.warning(
            "Unsupported Deepgram provider config type for pipelines",
            config_type=type(raw_config).__name__,
        )
        return None

    def _register_builtin_factories(self) -> None:
        if self._local_component_configs:
            factory_builders = {
                "local_stt": self._make_local_stt_factory,
                "local_llm": self._make_local_llm_factory,
                "local_tts": self._make_local_tts_factory,
            }
            for key, provider_config in self._local_component_configs.items():
                self.register_factory(key, factory_builders[key](provider_config))
            logger.info(
                "Local pipeline adapters registered",
                components=sorted(self._local_component_configs),
            )
        else:
            logger.debug("Local pipeline adapters not registered - provider config unavailable or disabled")

        if self._deepgram_provider_config:
            stt_factory = self._make_deepgram_stt_factory(self._deepgram_provider_config)
            flux_stt_factory = self._make_deepgram_flux_stt_factory(self._deepgram_provider_config)
            tts_factory = self._make_deepgram_tts_factory(self._deepgram_provider_config)

            self.register_factory("deepgram_stt", stt_factory)
            self.register_factory("deepgram_flux_stt", flux_stt_factory)
            self.register_factory("deepgram_tts", tts_factory)

            logger.info(
                "Deepgram pipeline adapters registered",
                stt_factory="deepgram_stt",
                flux_stt_factory="deepgram_flux_stt",
                tts_factory="deepgram_tts",
            )
        else:
            logger.debug("Deepgram pipeline adapters not registered - provider config unavailable")

        if self._openai_component_configs:
            factory_builders = {
                "openai_stt": self._make_openai_stt_factory,
                "openai_llm": self._make_openai_llm_factory,
                "openai_tts": self._make_openai_tts_factory,
            }
            for key, provider_config in self._openai_component_configs.items():
                self.register_factory(key, factory_builders[key](provider_config))
            logger.info(
                "OpenAI pipeline adapters registered",
                components=sorted(self._openai_component_configs),
            )
        else:
            logger.debug("OpenAI pipeline adapters not registered - provider config unavailable or invalid")

        if self._telnyx_llm_provider_config:
            llm_factory = self._make_telnyx_llm_factory(self._telnyx_llm_provider_config)
            self.register_factory("telnyx_llm", llm_factory)
            # Alias for typo tolerance.
            self.register_factory("telenyx_llm", llm_factory)
            try:
                host = (urlparse(str(self._telnyx_llm_provider_config.chat_base_url)).hostname or "").lower()
            except Exception:
                host = None
            logger.info(
                "Telnyx LLM pipeline adapter registered",
                llm_factory="telnyx_llm",
                host=host,
            )
        else:
            logger.debug("Telnyx LLM pipeline adapter not registered - API key unavailable or config missing")

        if self._minimax_llm_provider_config:
            llm_factory = self._make_minimax_llm_factory(self._minimax_llm_provider_config)
            self.register_factory("minimax_llm", llm_factory)
            try:
                host = (urlparse(str(self._minimax_llm_provider_config.chat_base_url)).hostname or "").lower()
            except Exception:
                host = None
            logger.info(
                "MiniMax LLM pipeline adapter registered",
                llm_factory="minimax_llm",
                host=host,
            )
        else:
            logger.debug("MiniMax LLM pipeline adapter not registered - API key unavailable or config missing")

        if self._google_provider_config:
            stt_factory = self._make_google_stt_factory(self._google_provider_config)
            llm_factory = self._make_google_llm_factory(self._google_provider_config)
            tts_factory = self._make_google_tts_factory(self._google_provider_config)

            self.register_factory("google_stt", stt_factory)
            self.register_factory("google_llm", llm_factory)
            self.register_factory("google_tts", tts_factory)

            logger.info(
                "Google pipeline adapters registered",
                stt_factory="google_stt",
                llm_factory="google_llm",
                tts_factory="google_tts",
            )
        else:
            logger.debug("Google pipeline adapters not registered - credentials unavailable or invalid")

        if self._groq_stt_provider_config:
            stt_factory = self._make_groq_stt_factory(self._groq_stt_provider_config)
            self.register_factory("groq_stt", stt_factory)
            logger.info(
                "Groq STT pipeline adapter registered",
                stt_factory="groq_stt",
                model=self._groq_stt_provider_config.stt_model,
            )
        else:
            logger.debug("Groq STT pipeline adapter not registered - API key unavailable or config missing")

        if self._groq_tts_provider_config:
            tts_factory = self._make_groq_tts_factory(self._groq_tts_provider_config)
            self.register_factory("groq_tts", tts_factory)
            logger.info(
                "Groq TTS pipeline adapter registered",
                tts_factory="groq_tts",
                model=self._groq_tts_provider_config.tts_model,
                voice=self._groq_tts_provider_config.voice,
            )
        else:
            logger.debug("Groq TTS pipeline adapter not registered - API key unavailable or config missing")

        # ElevenLabs TTS adapter
        if self._elevenlabs_provider_config:
            tts_factory = self._make_elevenlabs_tts_factory(self._elevenlabs_provider_config)
            self.register_factory("elevenlabs_tts", tts_factory)
            
            logger.info(
                "ElevenLabs pipeline adapters registered",
                tts_factory="elevenlabs_tts",
                voice_id=self._elevenlabs_provider_config.voice_id,
            )
        else:
            logger.debug("ElevenLabs pipeline adapters not registered - API key unavailable")

        # CAMB AI TTS adapter
        if self._cambai_provider_config:
            tts_factory = self._make_cambai_tts_factory(self._cambai_provider_config)
            self.register_factory("cambai_tts", tts_factory)
            logger.info(
                "CAMB AI TTS pipeline adapter registered",
                tts_factory="cambai_tts",
                voice_id=self._cambai_provider_config.voice_id,
                speech_model=self._cambai_provider_config.speech_model,
            )
        else:
            logger.debug("CAMB AI TTS pipeline adapter not registered - API key unavailable or config missing")

        # Fish Audio TTS adapters. Register each configured provider under its
        # exact YAML key so Admin UI-created custom ``*_tts`` instances work in
        # pipelines instead of only the canonical ``fishaudio_tts`` key.
        if self._fishaudio_component_configs:
            for component_key, provider_config in self._fishaudio_component_configs.items():
                tts_factory = self._make_fishaudio_tts_factory(provider_config)
                self.register_factory(component_key, tts_factory)
                logger.info(
                    "Fish Audio TTS pipeline adapter registered",
                    tts_factory=component_key,
                    model=provider_config.model,
                    reference_id=provider_config.reference_id,
                )
        else:
            logger.debug(
                "Fish Audio TTS pipeline adapters not registered - API key unavailable or config missing"
            )

        # Ollama LLM adapter - for self-hosted local LLMs
        # Read config from providers.ollama_llm in YAML if available
        ollama_provider_config = {}
        ollama_enabled = True
        providers = getattr(self.config, "providers", {}) or {}
        if isinstance(providers, dict) and "ollama_llm" in providers:
            ollama_cfg = providers.get("ollama_llm", {})
            if isinstance(ollama_cfg, dict):
                ollama_enabled = ollama_cfg.get("enabled", True) is not False
                if ollama_enabled:
                    ollama_provider_config = dict(ollama_cfg)

        if ollama_enabled:
            ollama_llm_factory = self._make_ollama_llm_factory(ollama_provider_config)
            self.register_factory("ollama_llm", ollama_llm_factory)
            configured_url = ollama_provider_config.get("base_url", "http://localhost:11434")
            logger.info(
                "Ollama LLM adapter registered",
                llm_factory="ollama_llm",
                configured_endpoint=configured_url,
                note="Self-hosted LLM with optional tool calling",
            )
        else:
            logger.debug("Ollama LLM adapter disabled by provider configuration")

        self._register_configured_llm_factories()

        # Azure STT adapters
        if self._azure_stt_provider_config:
            fast_factory = self._make_azure_stt_fast_factory(self._azure_stt_provider_config)
            realtime_factory = self._make_azure_stt_realtime_factory(self._azure_stt_provider_config)

            self.register_factory("azure_stt_fast", fast_factory)
            self.register_factory("azure_stt_realtime", realtime_factory)

            # The 'azure_stt' alias routes to fast or realtime based on provider config variant
            raw_variant = str(self._azure_stt_provider_config.variant or "realtime").strip().lower()
            chosen_variant = raw_variant if raw_variant in {"fast", "realtime"} else "realtime"
            if raw_variant not in {"fast", "realtime"}:
                logger.warning(
                    "Invalid Azure STT variant configured; defaulting alias to realtime",
                    configured_variant=raw_variant,
                )
            alias_factory = fast_factory if chosen_variant == "fast" else realtime_factory
            self.register_factory("azure_stt", alias_factory)

            logger.info(
                "Azure STT pipeline adapters registered",
                stt_fast_factory="azure_stt_fast",
                stt_realtime_factory="azure_stt_realtime",
                stt_alias=f"azure_stt -> azure_stt_{chosen_variant}",
                region=self._azure_stt_provider_config.region,
                language=self._azure_stt_provider_config.language,
            )
        else:
            logger.debug("Azure STT pipeline adapters not registered - API key unavailable or config missing")

        # Azure TTS adapter
        if self._azure_tts_provider_config:
            tts_factory = self._make_azure_tts_factory(self._azure_tts_provider_config)
            self.register_factory("azure_tts", tts_factory)
            logger.info(
                "Azure TTS pipeline adapter registered",
                tts_factory="azure_tts",
                region=self._azure_tts_provider_config.region,
                voice=self._azure_tts_provider_config.voice_name,
            )
        else:
            logger.debug("Azure TTS pipeline adapter not registered - API key unavailable or config missing")


        # Run last: explicit speech roles override shared legacy providers.
        self._register_configured_speech_factories()

    def _register_configured_speech_factories(self) -> None:
        """Explicit role entries cannot inherit another provider's factory."""
        providers = getattr(self.config, "providers", {}) or {}
        if not isinstance(providers, dict):
            return
        specs = {
            "openai": (OpenAIProviderConfig, "OPENAI_API_KEY", {
                "stt": self._make_openai_stt_factory, "tts": self._make_openai_tts_factory,
            }),
            "google": (GoogleProviderConfig, "GOOGLE_API_KEY", {
                "stt": self._make_google_stt_factory, "tts": self._make_google_tts_factory,
            }),
            "deepgram": (DeepgramProviderConfig, "DEEPGRAM_API_KEY", {
                "stt": self._make_deepgram_stt_factory, "tts": self._make_deepgram_tts_factory,
            }),
            "groq": (None, "GROQ_API_KEY", {
                "stt": self._make_groq_stt_factory, "tts": self._make_groq_tts_factory,
            }),
            "azure": (None, "AZURE_SPEECH_KEY", {
                "stt": self._make_azure_stt_realtime_factory, "tts": self._make_azure_tts_factory,
            }),
            "elevenlabs": (ElevenLabsProviderConfig, "ELEVENLABS_API_KEY", {
                "tts": self._make_elevenlabs_tts_factory,
            }),
            "cambai": (CambAiProviderConfig, "CAMB_API_KEY", {
                "tts": self._make_cambai_tts_factory,
            }),
        }
        for name, raw in providers.items():
            try:
                role = _extract_role(str(name))
            except PipelineOrchestratorError:
                continue
            if role not in {"stt", "tts"}:
                continue
            # An explicit entry owns this role even when its shape, kind or
            # capability is invalid. Never retain a shared legacy factory.
            self.register_factory(str(name), _make_placeholder_factory(role))
            # Fish performs its own per-instance hydration (including legacy
            # aliases and managed secrets). Restore only this entry's result.
            fish_config = self._fishaudio_component_configs.get(str(name))
            if isinstance(raw, (LocalProviderConfig, OpenAIProviderConfig)):
                typed_kind = "local" if isinstance(raw, LocalProviderConfig) else "openai"
                raw = {**raw.model_dump(exclude_unset=typed_kind == "openai"), "type": typed_kind}
            prefix = _extract_provider(str(name)) or ""
            kind = (
                str(raw.get("type") or prefix).strip().lower()
                if isinstance(raw, dict) else "fishaudio" if isinstance(raw, FishAudioProviderConfig) else None
            )
            if kind in {"full", "modular", "stt", "llm", "tts"}:
                kind = prefix
            if kind == "deepgram_flux":
                kind = "deepgram"
            def retain_extension():
                injected = self._injected_registry.get(str(name))
                if injected is not None:
                    self.register_factory(str(name), injected)
            if isinstance(raw, dict) and raw.get("enabled") is False:
                continue
            if role == "tts" and kind == "fishaudio" and fish_config is not None:
                self.register_factory(str(name), self._make_fishaudio_tts_factory(fish_config))
                continue
            if not isinstance(raw, dict):
                continue
            if kind == "local":
                local_config = self._hydrate_local_config(raw, component_key=str(name))
                if local_config is not None:
                    builder = self._make_local_stt_factory if role == "stt" else self._make_local_tts_factory
                    self.register_factory(str(name), builder(local_config))
                continue
            spec = specs.get(kind)
            if spec is None or role not in spec[2]:
                if kind not in {*specs, "local", "fishaudio"}:
                    retain_extension()
                continue
            if raw.get("enabled") is False:
                continue
            cls, legacy_env, builders = spec
            payload = dict(raw)
            if kind == "groq":
                cls = GroqSTTProviderConfig if role == "stt" else GroqTTSProviderConfig
            elif kind == "azure":
                cls = AzureSTTProviderConfig if role == "stt" else AzureTTSProviderConfig
            try:
                if kind == "openai" and str(name) in {"openai_stt", "openai_llm", "openai_tts"}:
                    base = providers.get("openai")
                    if isinstance(base, OpenAIProviderConfig):
                        base = base.model_dump(exclude_unset=True)
                    if isinstance(base, dict) and base.get("enabled") is not False:
                        payload = {**base, **payload}
                # Distinguish valid-but-unavailable built-ins from invalid
                # known settings before considering an injected extension.
                cls(**provider_settings_payload(cls, payload))
                # Preserve canonical OpenAI roles' historical shared-key fallback.
                if kind == "openai" and str(name) in self._openai_component_configs:
                    config = self._openai_component_configs[str(name)]
                else:
                    payload["api_key"] = resolve_secret_value(
                        payload,
                        file_field="api_key_file", env_field="api_key_env", inline_field="api_key",
                        legacy_env_names=() if kind == "google" and payload.get("credentials_path") else (legacy_env,),
                    )
                    has_google_credentials = kind == "google" and (
                        payload.get("credentials_path") or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
                    )
                    if not payload["api_key"] and not has_google_credentials:
                        if not any(payload.get(key) for key in ("api_key", "api_key_file", "api_key_env")):
                            retain_extension()
                        continue
                    if kind == "deepgram" and prefix == "deepgram_flux" and not payload.get("model"):
                        payload["model"] = "flux-general-en"
                    config = cls(**provider_settings_payload(cls, payload))
                builder = builders[role]
                if kind == "deepgram" and role == "stt" and config.model.startswith("flux-"):
                    builder = self._make_deepgram_flux_stt_factory
                elif kind == "azure" and role == "stt" and config.variant == "fast":
                    builder = self._make_azure_stt_fast_factory
                self.register_factory(str(name), builder(config))
            except Exception:
                logger.warning("Modular speech provider is unavailable: invalid configuration", component=str(name), provider_type=kind)

    def _register_configured_llm_factories(self) -> None:
        """Register every supported modular ``*_llm`` provider by its YAML key."""
        providers = getattr(self.config, "providers", {}) or {}
        if not isinstance(providers, dict):
            return

        for name, cfg in providers.items():
            if not isinstance(cfg, dict):
                continue
            try:
                role = _extract_role(name)
            except Exception:
                continue
            if role != "llm":
                continue
            if cfg.get("enabled") is False:
                continue
            provider_type = str(cfg.get("type", "")).strip().lower()
            provider_prefix = _extract_provider(str(name))
            if not provider_prefix:
                continue

            payload = dict(cfg)
            try:
                if provider_type == "openai":
                    payload["api_key"] = resolve_secret_value(
                        payload,
                        file_field="api_key_file",
                        env_field="api_key_env",
                        inline_field="api_key",
                        legacy_env_names=(f"{provider_prefix.upper()}_API_KEY",),
                    )
                    if not payload["api_key"]:
                        continue
                    factory = self._make_openai_llm_factory(OpenAIProviderConfig(**payload))
                elif provider_type == "ollama":
                    factory = self._make_ollama_llm_factory(payload)
                elif provider_type == "local":
                    local_cfg = self._hydrate_local_config(payload, component_key=str(name))
                    if local_cfg is None:
                        continue
                    factory = self._make_local_llm_factory(local_cfg)
                elif provider_type == "google":
                    payload["api_key"] = resolve_secret_value(
                        payload,
                        file_field="api_key_file",
                        env_field="api_key_env",
                        inline_field="api_key",
                        legacy_env_names=(f"{provider_prefix.upper()}_API_KEY", "GOOGLE_API_KEY"),
                    )
                    if not (
                        payload["api_key"]
                        or payload.get("credentials_path")
                        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
                    ):
                        continue
                    factory = self._make_google_llm_factory(GoogleProviderConfig(**payload))
                elif provider_type in {"telnyx", "telenyx"}:
                    payload["api_key"] = resolve_secret_value(
                        payload,
                        file_field="api_key_file",
                        env_field="api_key_env",
                        inline_field="api_key",
                        legacy_env_names=(f"{provider_prefix.upper()}_API_KEY", "TELNYX_API_KEY"),
                    )
                    if not payload["api_key"]:
                        continue
                    factory = self._make_telnyx_llm_factory(TelnyxLLMProviderConfig(**payload))
                elif provider_type == "minimax":
                    payload["api_key"] = resolve_secret_value(
                        payload,
                        file_field="api_key_file",
                        env_field="api_key_env",
                        inline_field="api_key",
                        legacy_env_names=(f"{provider_prefix.upper()}_API_KEY", "MINIMAX_API_KEY"),
                    )
                    if not payload["api_key"]:
                        continue
                    factory = self._make_minimax_llm_factory(MiniMaxLLMProviderConfig(**payload))
                else:
                    continue
            except Exception:
                logger.warning(
                    "Failed to register configured modular LLM",
                    component=str(name),
                    provider_type=provider_type,
                    exc_info=True,
                )
                continue
            self.register_factory(str(name), factory)

    def _make_ollama_llm_factory(self, provider_config: Dict[str, Any]) -> ComponentFactory:
        """Create factory for Ollama LLM adapter (self-hosted local models)."""
        # Merge provider config with pipeline options at runtime
        base_config = dict(provider_config)
        
        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            # Provider config from YAML takes precedence, runtime options can override
            merged = dict(base_config)
            merged.update(options or {})
            return OllamaLLMAdapter(
                self.config,
                merged,
            )
        return factory

    def _make_local_stt_factory(
        self,
        provider_config: LocalProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return LocalSTTAdapter(
                component_key,
                self.config,
                LocalProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_local_llm_factory(
        self,
        provider_config: LocalProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return LocalLLMAdapter(
                component_key,
                self.config,
                LocalProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_local_tts_factory(
        self,
        provider_config: LocalProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return LocalTTSAdapter(
                component_key,
                self.config,
                LocalProviderConfig(**config_payload),
                options,
            )

        return factory

    

    def _make_deepgram_stt_factory(
        self,
        provider_config: DeepgramProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return DeepgramSTTAdapter(
                component_key,
                self.config,
                DeepgramProviderConfig(**config_payload),
                options,
            )

        return factory
    
    def _make_deepgram_flux_stt_factory(
        self,
        provider_config: DeepgramProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return DeepgramFluxSTTAdapter(
                component_key,
                self.config,
                DeepgramProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_openai_stt_factory(
        self,
        provider_config: OpenAIProviderConfig,
    ) -> ComponentFactory:
        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return OpenAISTTAdapter(
                component_key,
                self.config,
                provider_config.model_copy(deep=True),
                options,
            )

        return factory

    def _make_openai_llm_factory(
        self,
        provider_config: OpenAIProviderConfig,
    ) -> ComponentFactory:
        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return OpenAILLMAdapter(
                component_key,
                self.config,
                provider_config.model_copy(deep=True),
                options,
            )

        return factory

    def _make_telnyx_llm_factory(
        self,
        provider_config: TelnyxLLMProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return TelnyxLLMAdapter(
                component_key,
                self.config,
                TelnyxLLMProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_minimax_llm_factory(
        self,
        provider_config: MiniMaxLLMProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return MiniMaxLLMAdapter(
                component_key,
                self.config,
                MiniMaxLLMProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_openai_tts_factory(
        self,
        provider_config: OpenAIProviderConfig,
    ) -> ComponentFactory:
        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return OpenAITTSAdapter(
                component_key,
                self.config,
                provider_config.model_copy(deep=True),
                options,
            )

        return factory

    def _make_deepgram_tts_factory(
        self,
        provider_config: DeepgramProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return DeepgramTTSAdapter(
                component_key,
                self.config,
                DeepgramProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_google_stt_factory(
        self,
        provider_config: GoogleProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return GoogleSTTAdapter(
                component_key,
                self.config,
                GoogleProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_google_llm_factory(
        self,
        provider_config: GoogleProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return GoogleLLMAdapter(
                component_key,
                self.config,
                GoogleProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_google_tts_factory(
        self,
        provider_config: GoogleProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return GoogleTTSAdapter(
                component_key,
                self.config,
                GoogleProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_elevenlabs_tts_factory(
        self,
        provider_config: ElevenLabsProviderConfig,
    ) -> ComponentFactory:
        """Create factory for ElevenLabs TTS adapter."""
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return ElevenLabsTTSAdapter(
                component_key,
                self.config,
                ElevenLabsProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_cambai_tts_factory(
        self,
        provider_config: CambAiProviderConfig,
    ) -> ComponentFactory:
        """Create factory for CAMB AI TTS adapter."""
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return CambAiTTSAdapter(
                component_key,
                self.config,
                CambAiProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_fishaudio_tts_factory(
        self,
        provider_config: FishAudioProviderConfig,
    ) -> ComponentFactory:
        """Create factory for Fish Audio TTS adapter."""
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return FishAudioTTSAdapter(
                component_key,
                self.config,
                FishAudioProviderConfig(**config_payload),
                options,
            )

        return factory

    def _hydrate_google_config(self) -> Optional[GoogleProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("google")
        if not raw_config:
            return None
        if (
            isinstance(raw_config, dict) and raw_config.get("enabled") is False
        ) or getattr(raw_config, "enabled", None) is False:
            logger.debug("Google pipeline adapters disabled by provider configuration")
            return None
        if isinstance(raw_config, (GoogleProviderConfig, dict)):
            try:
                payload = (
                    raw_config.model_dump()
                    if isinstance(raw_config, GoogleProviderConfig)
                    else dict(raw_config)
                )
                payload["api_key"] = resolve_secret_value(
                    payload,
                    file_field="api_key_file",
                    env_field="api_key_env",
                    inline_field="api_key",
                    legacy_env_names=() if payload.get("credentials_path") else ("GOOGLE_API_KEY",),
                )
                config = GoogleProviderConfig(**payload)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Google provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported Google provider config type for pipelines",
                config_type=type(raw_config).__name__,
            )
            return None

        if not (
            config.api_key
            or config.credentials_path
            or os.getenv("GOOGLE_API_KEY")
            or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        ):
            logger.warning(
                "Google pipeline adapters require GOOGLE_API_KEY or GOOGLE_APPLICATION_CREDENTIALS; falling back to placeholder adapters",
            )
            return None

        return config

    def _hydrate_elevenlabs_config(self) -> Optional[ElevenLabsProviderConfig]:
        """Hydrate ElevenLabs provider config from YAML or env."""
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("elevenlabs")
        if not raw_config:
            # Fallback: accept modular elevenlabs_tts provider.
            # AAVA-181: Skip full-agent type providers (elevenlabs_agent) — they
            # have their own config path and different voice/model semantics.
            for name, cfg in providers.items():
                try:
                    lower = str(name).lower()
                except Exception:
                    lower = ""
                if not isinstance(cfg, dict):
                    continue
                cfg_type = str(cfg.get("type", "")).lower()
                if cfg_type in ("elevenlabs_agent", "full"):
                    continue
                # Also skip providers with all three capabilities (full agents)
                cfg_caps = cfg.get("capabilities", [])
                if isinstance(cfg_caps, list) and "stt" in cfg_caps and "llm" in cfg_caps and "tts" in cfg_caps:
                    continue
                if lower.startswith("elevenlabs_") or cfg_type == "elevenlabs":
                    raw_config = cfg
                    break
        if not raw_config:
            # Check if API key exists in env (allow usage without explicit provider config)
            api_key = os.getenv("ELEVENLABS_API_KEY")
            if api_key:
                return ElevenLabsProviderConfig(api_key=api_key)
            return None
        if isinstance(raw_config, ElevenLabsProviderConfig):
            config = raw_config
        elif isinstance(raw_config, dict):
            try:
                # AAVA-181: Filter out Admin UI metadata fields (name, type,
                # capabilities, continuous_input) and empty strings that would
                # override Pydantic defaults (e.g., base_url: '').
                el_fields = set(ElevenLabsProviderConfig.model_fields.keys())
                filtered = {}
                for k, v in raw_config.items():
                    if k not in el_fields:
                        continue
                    if isinstance(v, str) and v == "":
                        continue
                    filtered[k] = v
                config = ElevenLabsProviderConfig(**filtered)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate ElevenLabs provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported ElevenLabs provider config type for pipelines",
                config_type=type(raw_config).__name__,
            )
            return None

        # Check for API key
        if not config.api_key and not os.getenv("ELEVENLABS_API_KEY"):
            logger.warning(
                "ElevenLabs pipeline adapters require ELEVENLABS_API_KEY; falling back to placeholder adapters",
            )
            return None

        # Fill API key from env if not in config
        if not config.api_key:
            config = ElevenLabsProviderConfig(
                **{**config.model_dump(), "api_key": os.getenv("ELEVENLABS_API_KEY")}
            )

        return config

    def _hydrate_fishaudio_component_configs(self) -> Dict[str, FishAudioProviderConfig]:
        """Hydrate every enabled Fish Audio TTS provider from YAML or env."""
        providers = getattr(self.config, "providers", {}) or {}
        candidates: Dict[str, Any] = {}
        if isinstance(providers, dict):
            for name, provider in providers.items():
                if str(name) == "fishaudio" and "fishaudio_tts" in providers:
                    continue  # Explicit role always owns the canonical alias.
                if not isinstance(provider, (dict, FishAudioProviderConfig)):
                    continue
                provider_type = (
                    str(provider.get("type") or "").strip().lower()
                    if isinstance(provider, dict)
                    else "fishaudio"
                )
                try:
                    role = _extract_role(str(name))
                except Exception:
                    role = None
                if str(name) in {"fishaudio", "fishaudio_tts"} or (
                    role == "tts" and provider_type == "fishaudio"
                ):
                    component_key = (
                        "fishaudio_tts" if str(name) == "fishaudio" else str(name)
                    )
                    candidates[component_key] = provider

        if not candidates:
            api_key = os.getenv("FISH_AUDIO_API_KEY")
            reference_id = os.getenv("FISH_AUDIO_REFERENCE_ID")
            if api_key and reference_id:
                return {
                    "fishaudio_tts": FishAudioProviderConfig(
                        api_key=api_key,
                        reference_id=reference_id,
                    )
                }
            return {}

        hydrated: Dict[str, FishAudioProviderConfig] = {}
        for component_key, raw_config in candidates.items():
            if isinstance(raw_config, FishAudioProviderConfig):
                payload = raw_config.model_dump()
            else:
                if raw_config.get("enabled") is False:
                    logger.debug(
                        "Fish Audio TTS adapter disabled by provider configuration",
                        component=component_key,
                    )
                    continue
                payload = dict(raw_config)
            try:
                known_fields = set(FishAudioProviderConfig.model_fields.keys())
                filtered = {}
                for key, value in payload.items():
                    if key not in known_fields:
                        continue
                    if isinstance(value, str) and value == "":
                        continue
                    filtered[key] = value
                filtered["api_key"] = resolve_secret_value(
                    payload,
                    file_field="api_key_file",
                    env_field="api_key_env",
                    inline_field="api_key",
                    legacy_env_names=("FISH_AUDIO_API_KEY",),
                )
                config = FishAudioProviderConfig(**filtered)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Fish Audio provider config for pipelines",
                    component=component_key,
                    error=str(exc),
                )
                continue

            if not config.enabled:
                continue
            if not config.api_key:
                logger.warning(
                    "Fish Audio TTS adapter requires a configured API key",
                    component=component_key,
                )
                continue
            if not str(config.reference_id or "").strip():
                logger.warning(
                    "Fish Audio TTS adapter requires a reference_id voice model",
                    component=component_key,
                )
                continue
            hydrated[component_key] = config

        return hydrated

    def _hydrate_cambai_config(self) -> Optional[CambAiProviderConfig]:
        """Hydrate CAMB AI provider config from YAML or env."""
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("cambai") or providers.get("cambai_tts")
        if not raw_config:
            # Check if API key exists in env
            api_key = os.getenv("CAMB_API_KEY")
            if api_key:
                return CambAiProviderConfig(api_key=api_key)
            return None
        if isinstance(raw_config, CambAiProviderConfig):
            config = raw_config
        elif isinstance(raw_config, dict):
            try:
                camb_fields = set(CambAiProviderConfig.model_fields.keys())
                filtered = {}
                for k, v in raw_config.items():
                    if k not in camb_fields:
                        continue
                    if isinstance(v, str) and v == "":
                        continue
                    filtered[k] = v
                config = CambAiProviderConfig(**filtered)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate CAMB AI provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            return None

        if not config.api_key and not os.getenv("CAMB_API_KEY"):
            logger.warning(
                "CAMB AI pipeline adapter requires CAMB_API_KEY; falling back to placeholder adapter",
            )
            return None

        if not config.api_key:
            config = CambAiProviderConfig(
                **{**config.model_dump(), "api_key": os.getenv("CAMB_API_KEY")}
            )

        return config

    def _hydrate_openai_config(
        self,
        raw_config: Any,
        *,
        component_key: str,
        base_config: Optional[Dict[str, Any]] = None,
    ) -> Optional[OpenAIProviderConfig]:
        if isinstance(raw_config, dict) and not raw_config.get("enabled", True):
            logger.debug("OpenAI pipeline component disabled", component=component_key)
            return None

        merged: Dict[str, Any] = dict(base_config or {})
        if isinstance(raw_config, dict):
            merged.update(raw_config)
        elif isinstance(raw_config, OpenAIProviderConfig):
            merged.update(raw_config.model_dump(exclude_unset=True))
        elif raw_config is not None:
            logger.warning(
                "Unsupported OpenAI provider config type for pipelines",
                component=component_key,
                config_type=type(raw_config).__name__,
            )
            return None

        if not merged and not isinstance(raw_config, OpenAIProviderConfig):
            return None

        provider_prefix = _extract_provider(component_key) or "openai"
        merged["api_key"] = resolve_secret_value(
            merged,
            file_field="api_key_file",
            env_field="api_key_env",
            inline_field="api_key",
            legacy_env_names=(f"{provider_prefix.upper()}_API_KEY",),
        )

        try:
            config = OpenAIProviderConfig(**merged)
        except Exception as exc:
            logger.warning(
                "Failed to hydrate OpenAI provider config for pipelines",
                component=component_key,
                error=str(exc),
            )
            return None

        if not config.api_key:
            logger.warning(
                "OpenAI pipeline component requires an API key; using placeholder adapter",
                component=component_key,
            )
            return None
        return config

    def _hydrate_openai_component_configs(self) -> Dict[str, OpenAIProviderConfig]:
        """Hydrate OpenAI STT/LLM/TTS without merging role-specific settings."""
        providers = getattr(self.config, "providers", {}) or {}
        raw_base = providers.get("openai")
        base: Dict[str, Any] = {}
        if isinstance(raw_base, dict):
            if raw_base.get("enabled", True):
                base.update(raw_base)
        elif isinstance(raw_base, OpenAIProviderConfig):
            base.update(raw_base.model_dump(exclude_unset=True))

        configs: Dict[str, OpenAIProviderConfig] = {}
        for role in ("stt", "llm", "tts"):
            key = f"openai_{role}"
            if key in providers:
                config = self._hydrate_openai_config(
                    providers.get(key), component_key=key, base_config=base
                )
            else:
                config = self._hydrate_openai_config(
                    raw_base, component_key=key
                )
            if config is not None:
                configs[key] = config
        return configs

    def _hydrate_telnyx_llm_config(self) -> Optional[TelnyxLLMProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        raw = (
            providers.get("telnyx_llm")
            or providers.get("telenyx_llm")
            or providers.get("telnyx")
            or providers.get("telenyx")
        )
        merged: Dict[str, Any] = {}

        if isinstance(raw, dict) and raw.get("enabled") is False:
            logger.debug("Telnyx LLM adapter disabled by provider configuration")
            return None

        if isinstance(raw, TelnyxLLMProviderConfig):
            merged.update(raw.model_dump())
        elif isinstance(raw, dict):
            merged.update(raw)
        elif isinstance(raw, OpenAIProviderConfig):
            merged.update(raw.model_dump())

        if not merged:
            for _, cfg in providers.items():
                if not isinstance(cfg, dict):
                    continue
                base = str(cfg.get("chat_base_url") or cfg.get("base_url") or "").strip()
                try:
                    host = (urlparse(base).hostname or "").lower()
                except Exception:
                    host = ""
                if host == "api.telnyx.com":
                    merged.update(cfg)
                    break

        if not merged:
            return None

        merged.setdefault("chat_base_url", "https://api.telnyx.com/v2/ai")
        merged["api_key"] = resolve_secret_value(
            merged,
            file_field="api_key_file",
            env_field="api_key_env",
            inline_field="api_key",
            legacy_env_names=("TELNYX_API_KEY",),
        )

        try:
            config = TelnyxLLMProviderConfig(**merged)
        except Exception as exc:
            logger.warning(
                "Failed to hydrate Telnyx LLM provider config for pipelines",
                error=str(exc),
            )
            return None

        if not config.api_key:
            logger.warning("Telnyx pipeline adapter requires TELNYX_API_KEY; falling back to placeholder adapters")
            return None

        return config

    def _hydrate_minimax_llm_config(self) -> Optional[MiniMaxLLMProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        raw = providers.get("minimax_llm") or providers.get("minimax")
        merged: Dict[str, Any] = {}

        if isinstance(raw, dict) and raw.get("enabled") is False:
            logger.debug("MiniMax LLM adapter disabled by provider configuration")
            return None

        if isinstance(raw, MiniMaxLLMProviderConfig):
            merged.update(raw.model_dump())
        elif isinstance(raw, dict):
            merged.update(raw)

        if not merged:
            for _, cfg in providers.items():
                if not isinstance(cfg, dict):
                    continue
                base = str(cfg.get("chat_base_url") or cfg.get("base_url") or "").strip()
                try:
                    host = (urlparse(base).hostname or "").lower()
                except Exception:
                    host = ""
                if host in ("api.minimax.io", "api.minimaxi.com"):
                    merged.update(cfg)
                    break

        if not merged:
            return None

        merged.setdefault("chat_base_url", "https://api.minimax.io/v1")
        merged["api_key"] = resolve_secret_value(
            merged,
            file_field="api_key_file",
            env_field="api_key_env",
            inline_field="api_key",
            legacy_env_names=("MINIMAX_API_KEY",),
        )

        try:
            config = MiniMaxLLMProviderConfig(**merged)
        except Exception as exc:
            logger.warning(
                "Failed to hydrate MiniMax LLM provider config for pipelines",
                error=str(exc),
            )
            return None

        if not config.api_key:
            logger.warning("MiniMax pipeline adapter requires MINIMAX_API_KEY; falling back to placeholder adapters")
            return None

        return config

    def _hydrate_groq_stt_config(self) -> Optional[GroqSTTProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("groq_stt")
        if not raw_config:
            for name, cfg in providers.items():
                if not isinstance(cfg, dict):
                    continue
                try:
                    role = _extract_role(str(name))
                except Exception:
                    continue
                if role != "stt":
                    continue
                if str(cfg.get("type", "")).lower() != "groq":
                    continue
                raw_config = cfg
                break
        if not raw_config:
            return None
        if isinstance(raw_config, GroqSTTProviderConfig):
            config = raw_config
        elif isinstance(raw_config, dict):
            try:
                config = GroqSTTProviderConfig(**raw_config)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Groq STT provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported Groq STT provider config type for pipelines",
                config_type=type(raw_config).__name__,
            )
            return None

        if not config.enabled:
            return None

        if not config.api_key:
            config.api_key = os.getenv("GROQ_API_KEY")

        if not config.api_key:
            logger.warning("Groq STT pipeline adapter requires GROQ_API_KEY; falling back to placeholder adapters")
            return None

        return config

    def _hydrate_groq_tts_config(self) -> Optional[GroqTTSProviderConfig]:
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("groq_tts")
        if not raw_config:
            for name, cfg in providers.items():
                if not isinstance(cfg, dict):
                    continue
                try:
                    role = _extract_role(str(name))
                except Exception:
                    continue
                if role != "tts":
                    continue
                if str(cfg.get("type", "")).lower() != "groq":
                    continue
                raw_config = cfg
                break
        if not raw_config:
            return None
        if isinstance(raw_config, GroqTTSProviderConfig):
            config = raw_config
        elif isinstance(raw_config, dict):
            try:
                config = GroqTTSProviderConfig(**raw_config)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Groq TTS provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported Groq TTS provider config type for pipelines",
                config_type=type(raw_config).__name__,
            )
            return None

        if not config.enabled:
            return None

        if not config.api_key:
            config.api_key = os.getenv("GROQ_API_KEY")

        if not config.api_key:
            logger.warning("Groq TTS pipeline adapter requires GROQ_API_KEY; falling back to placeholder adapters")
            return None

        return config

    def _make_groq_stt_factory(self, provider_config: GroqSTTProviderConfig) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return GroqSTTAdapter(
                component_key,
                self.config,
                GroqSTTProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_groq_tts_factory(self, provider_config: GroqTTSProviderConfig) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return GroqTTSAdapter(
                component_key,
                self.config,
                GroqTTSProviderConfig(**config_payload),
                options,
            )

        return factory

    # ------------------------------------------------------------------
    # Azure Speech Service — hydration + factories
    # ------------------------------------------------------------------

    def _hydrate_azure_stt_config(self) -> Optional[AzureSTTProviderConfig]:
        """Hydrate Azure STT provider config from YAML providers block."""
        providers = getattr(self.config, "providers", {}) or {}
        # Accept 'azure_stt', 'azure_stt_fast', 'azure_stt_realtime' as provider block names
        raw_config = (
            providers.get("azure_stt")
            or providers.get("azure_stt_fast")
            or providers.get("azure_stt_realtime")
        )
        if not raw_config:
            return None
        if isinstance(raw_config, AzureSTTProviderConfig):
            config = raw_config
        elif isinstance(raw_config, dict):
            try:
                config = AzureSTTProviderConfig(**raw_config)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Azure STT provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported Azure STT provider config type for pipelines",
                config_type=type(raw_config).__name__,
            )
            return None

        if not getattr(config, "enabled", True):
            return None

        if not config.api_key:
            config.api_key = os.getenv("AZURE_SPEECH_KEY")

        if not config.api_key:
            logger.warning(
                "Azure STT pipeline adapter requires AZURE_SPEECH_KEY; falling back to placeholder adapters"
            )
            return None

        return config

    def _hydrate_azure_tts_config(self) -> Optional[AzureTTSProviderConfig]:
        """Hydrate Azure TTS provider config from YAML providers block."""
        providers = getattr(self.config, "providers", {}) or {}
        raw_config = providers.get("azure_tts")
        if not raw_config:
            return None
        if isinstance(raw_config, AzureTTSProviderConfig):
            config = raw_config
        elif isinstance(raw_config, dict):
            try:
                config = AzureTTSProviderConfig(**raw_config)
            except Exception as exc:
                logger.warning(
                    "Failed to hydrate Azure TTS provider config for pipelines",
                    error=str(exc),
                )
                return None
        else:
            logger.warning(
                "Unsupported Azure TTS provider config type for pipelines",
                config_type=type(raw_config).__name__,
            )
            return None

        if not getattr(config, "enabled", True):
            return None

        if not config.api_key:
            config.api_key = os.getenv("AZURE_SPEECH_KEY")

        if not config.api_key:
            logger.warning(
                "Azure TTS pipeline adapter requires AZURE_SPEECH_KEY; falling back to placeholder adapters"
            )
            return None

        return config

    def _make_azure_stt_fast_factory(
        self,
        provider_config: AzureSTTProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return AzureSTTFastAdapter(
                component_key,
                self.config,
                AzureSTTProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_azure_stt_realtime_factory(
        self,
        provider_config: AzureSTTProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return AzureSTTRealtimeAdapter(
                component_key,
                self.config,
                AzureSTTProviderConfig(**config_payload),
                options,
            )

        return factory

    def _make_azure_tts_factory(
        self,
        provider_config: AzureTTSProviderConfig,
    ) -> ComponentFactory:
        config_payload = provider_config.model_dump()

        def factory(component_key: str, options: Dict[str, Any]) -> Component:
            return AzureTTSAdapter(
                component_key,
                self.config,
                AzureTTSProviderConfig(**config_payload),
                options,
            )

        return factory

    def _resolve_factory(self, component_key: str) -> ComponentFactory:
        factory = self._registry.get(component_key)
        if factory:
            return factory

        role = _extract_role(component_key)
        wildcard_key = f"*_{role}"
        factory = self._registry.get(wildcard_key)
        if factory:
            # Cache the wildcard resolution for quicker lookups next time.
            self._registry[component_key] = factory
            return factory

        raise PipelineOrchestratorError(f"No component factory registered for '{component_key}'")

    def _build_component(self, component_key: str, options: Dict[str, Any]) -> Component:
        factory = self._resolve_factory(component_key)
        return factory(component_key, options)

    def _derive_primary_provider(self, entry: PipelineEntry) -> Optional[str]:
        for key in (entry.llm, entry.tts, entry.stt):
            provider = _extract_provider(key)
            if provider:
                return provider
        return None

    def _validate_pipeline_entry(self, pipeline_name: str, entry: PipelineEntry) -> None:
        """Validate pipeline component resolution (static check)."""
        for key in (entry.stt, entry.llm, entry.tts):
            factory = self._resolve_factory(key)
            if getattr(factory, _PLACEHOLDER_FACTORY_ATTR, None):
                raise PipelineOrchestratorError(self._format_placeholder_error(pipeline_name, key))

    def _format_placeholder_error(self, pipeline_name: str, component_key: str) -> str:
        role = "unknown"
        provider = None
        try:
            role = _extract_role(component_key)
        except Exception:
            role = "unknown"
        try:
            provider = _extract_provider(component_key)
        except Exception:
            provider = None

        hints = []
        if provider in ("openai", "openai_realtime"):
            hints.append("Set OPENAI_API_KEY (and configure providers.openai_llm/providers.openai_stt/providers.openai_tts).")
        elif provider == "google":
            hints.append("Set GOOGLE_API_KEY or GOOGLE_APPLICATION_CREDENTIALS.")
        elif provider == "elevenlabs":
            hints.append("Set ELEVENLABS_API_KEY.")
        elif provider == "deepgram":
            hints.append("Set DEEPGRAM_API_KEY and configure providers.deepgram.")
        elif provider == "local":
            hints.append("Ensure providers.local is enabled and local-ai-server is reachable.")
        elif provider == "groq":
            hints.append("Set GROQ_API_KEY and configure providers.groq_stt/providers.groq_tts.")
        elif provider in ("telnyx", "telenyx"):
            hints.append("Set TELNYX_API_KEY and configure providers.telnyx_llm.")
        elif provider == "minimax":
            hints.append("Set MINIMAX_API_KEY and configure providers.minimax_llm.")

        hint = f" Hint: {' '.join(hints)}" if hints else ""
        return f"Pipeline '{pipeline_name}' cannot resolve {role} component '{component_key}' (placeholder adapter).{hint}"
    
    async def _validate_pipeline_connectivity(self, pipeline_name: str, entry: PipelineEntry) -> Dict[str, Any]:
        """Validate pipeline components can connect to required services.
        
        Returns:
            Dict with:
                - healthy: bool
                - failures: List[Dict] - Component failure details
        """
        failures = []
        options_map = entry.options or {}
        
        # Validate STT
        try:
            stt_options = dict(options_map.get("stt", {}))
            stt_adapter = self._build_component(entry.stt, stt_options)
            result = await self._validate_disposable_adapter(stt_adapter, stt_options)
            if not result.get("healthy"):
                failures.append({
                    "component": "stt",
                    "key": entry.stt,
                    "error": result.get("error"),
                    "details": result.get("details", {}),
                })
                logger.error(
                    "Pipeline STT validation FAILED",
                    pipeline=pipeline_name,
                    component_key=entry.stt,
                    error=result.get("error"),
                    details=result.get("details", {}),
                )
        except Exception as exc:
            failures.append({
                "component": "stt",
                "key": entry.stt,
                "error": f"Validation exception: {exc}",
                "details": {},
            })
            logger.error(
                "Pipeline STT validation exception",
                pipeline=pipeline_name,
                component_key=entry.stt,
                exc_info=True,
            )
        
        # Classify the instantiated adapter, including aliases and retyped providers.
        uses_builtin_llm = None
        try:
            llm_options = dict(options_map.get("llm", {}))
            llm_adapter = self._build_component(entry.llm, llm_options)
            uses_builtin_llm = isinstance(llm_adapter, LocalLLMAdapter)
            result = await self._validate_disposable_adapter(llm_adapter, llm_options)
            if not result.get("healthy"):
                failures.append({
                    "component": "llm",
                    "key": entry.llm,
                    "error": result.get("error"),
                    "details": result.get("details", {}),
                })
                logger.error(
                    "Pipeline LLM validation FAILED",
                    pipeline=pipeline_name,
                    component_key=entry.llm,
                    error=result.get("error"),
                    details=result.get("details", {}),
                )
        except Exception as exc:
            failures.append({
                "component": "llm",
                "key": entry.llm,
                "error": f"Validation exception: {exc}",
                "details": {},
            })
            logger.error(
                "Pipeline LLM validation exception",
                pipeline=pipeline_name,
                component_key=entry.llm,
                exc_info=True,
            )
        
        # Validate TTS
        try:
            tts_options = dict(options_map.get("tts", {}))
            tts_adapter = self._build_component(entry.tts, tts_options)
            result = await self._validate_disposable_adapter(tts_adapter, tts_options)
            if not result.get("healthy"):
                failures.append({
                    "component": "tts",
                    "key": entry.tts,
                    "error": result.get("error"),
                    "details": result.get("details", {}),
                })
                logger.error(
                    "Pipeline TTS validation FAILED",
                    pipeline=pipeline_name,
                    component_key=entry.tts,
                    error=result.get("error"),
                    details=result.get("details", {}),
                )
        except Exception as exc:
            failures.append({
                "component": "tts",
                "key": entry.tts,
                "error": f"Validation exception: {exc}",
                "details": {},
            })
            logger.error(
                "Pipeline TTS validation exception",
                pipeline=pipeline_name,
                component_key=entry.tts,
                exc_info=True,
            )
        
        healthy = len(failures) == 0
        if healthy:
            logger.info(
                "Pipeline validation SUCCESS",
                pipeline=pipeline_name,
                components={"stt": entry.stt, "llm": entry.llm, "tts": entry.tts},
            )
        
        return {"healthy": healthy, "failures": failures, "uses_builtin_llm": uses_builtin_llm}

    def _build_resolution(
        self,
        call_id: str,
        pipeline_name: str,
        entry: PipelineEntry,
    ) -> PipelineResolution:
        options_map = entry.options or {}
        stt_options = dict(options_map.get("stt", {}))
        llm_options = dict(options_map.get("llm", {}))
        tts_options = dict(options_map.get("tts", {}))

        # Tools are allowlisted per-context (engine injects llm_options["tools"]).
        # Do not allow pipeline-level tool configuration.

        stt_adapter = self._build_component(entry.stt, stt_options)
        llm_adapter = self._build_component(entry.llm, llm_options)
        tts_adapter = self._build_component(entry.tts, tts_options)

        primary_provider = self._derive_primary_provider(entry)

        return PipelineResolution(
            call_id=call_id,
            pipeline_name=pipeline_name,
            stt_key=entry.stt,
            stt_adapter=stt_adapter,
            stt_options=stt_options,
            llm_key=entry.llm,
            llm_adapter=llm_adapter,
            llm_options=llm_options,
            tts_key=entry.tts,
            tts_adapter=tts_adapter,
            tts_options=tts_options,
            primary_provider=primary_provider,
        )

    async def _shutdown_component(self, component: Component, call_id: str) -> None:
        try:
            await component.close_call(call_id)
        except NotImplementedError:
            logger.debug(
                "Placeholder component close_call not implemented",
                call_id=call_id,
                component_key=getattr(component, "component_key", repr(component)),
            )
        except Exception as exc:
            logger.warning(
                "Pipeline component close_call failed",
                call_id=call_id,
                component_key=getattr(component, "component_key", repr(component)),
                error=str(exc),
                exc_info=True,
            )

        try:
            await component.stop()
        except NotImplementedError:
            logger.debug(
                "Placeholder component stop not implemented",
                call_id=call_id,
                component_key=getattr(component, "component_key", repr(component)),
            )
        except Exception as exc:
            logger.warning(
                "Pipeline component stop failed",
                call_id=call_id,
                component_key=getattr(component, "component_key", repr(component)),
                error=str(exc),
                exc_info=True,
            )


__all__ = [
    "PipelineOrchestrator",
    "PipelineResolution",
    "PipelineOrchestratorError",
]

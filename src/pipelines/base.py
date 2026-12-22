"""
Foundational pipeline abstractions for composing STT, LLM, and TTS components.

This module defines lightweight async interfaces that individual adapters
(local server, Deepgram, OpenAI, Google, etc.) can implement. The
`PipelineOrchestrator` (see orchestrator.py) uses these contracts to build
per-call pipelines that the Engine can drive without being tied to any single
provider.
"""

from __future__ import annotations

import asyncio
import json
import os
from urllib.parse import urlsplit
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator, Dict, Any, Optional, List, Union

try:
    import aiohttp
except ImportError:
    aiohttp = None

try:
    import websockets
except ImportError:
    websockets = None


def _probe_url(url: str):
    if not isinstance(url, str) or "\\" in url or "#" in url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise ValueError("Invalid probe URL")
    parsed = urlsplit(url)
    if "%" in parsed.netloc or parsed.port == 0 or parsed.scheme not in {"http", "https", "ws", "wss"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid probe URL")
    return parsed


def _provider_host(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


if websockets:
    class _ProbeConnect(websockets.connect):
        def process_redirect(self, exc):
            # Connectivity probes never follow redirects with credentials.
            return exc


STREAMING_STT_FORMAT_ALIASES: frozenset[str] = frozenset({
    "pcm16",
    "pcm16_16k",
    "pcm16-16k",
    "linear16",
})


def parse_tool_call_arguments(arguments: Any) -> Dict[str, Any]:
    """Decode a chat-completions tool call's ``arguments`` into a dict.

    Parameterless calls often arrive with an empty string (or null) instead of
    ``"{}"``, and some servers send an object instead of a JSON string. Both
    mean "no parameters" / "these parameters", not a malformed call. Invalid
    JSON still raises ``json.JSONDecodeError``; non-object JSON values other
    than null raise ``TypeError`` so tool execution always receives a dict.
    """
    if isinstance(arguments, dict):
        return arguments
    if arguments is None or (isinstance(arguments, str) and not arguments.strip()):
        return {}
    decoded = json.loads(arguments)
    if decoded is None:
        return {}
    if not isinstance(decoded, dict):
        raise TypeError("Tool-call arguments must decode to a JSON object")
    return decoded


@dataclass
class LLMResponse:
    """Standard response from an LLM, containing text and/or tool calls."""
    text: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class Component(ABC):
    """Base class for all pipeline components."""

    async def start(self) -> None:
        """Warm up component resources (optional)."""

    async def stop(self) -> None:
        """Release resources (optional)."""

    async def open_call(self, call_id: str, options: Dict[str, Any]) -> None:
        """Prepare per-call state (optional)."""

    async def close_call(self, call_id: str) -> None:
        """Release per-call state (optional)."""

    def _auto_detect_credentials(self, options: Dict[str, Any]) -> Optional[str]:
        """Smart credential detection from options or environment.
        
        Auto-finds API keys based on component naming patterns:
        - deepgram_stt -> DEEPGRAM_API_KEY
        - openai_llm -> OPENAI_API_KEY
        - google_tts -> GOOGLE_API_KEY or GOOGLE_APPLICATION_CREDENTIALS
        - local_* -> No credentials needed
        """
        # Check explicit api_key in options first
        if options.get("api_key"):
            return options["api_key"]
        
        # Derive provider name from component_key
        component_key = getattr(self, "component_key", "")
        if not component_key:
            return None
        
        # Extract provider prefix (e.g., "deepgram" from "deepgram_stt")
        provider_prefix = component_key.split("_")[0].upper()
        
        # Local components don't need API keys
        if provider_prefix == "LOCAL":
            return None
        
        # Try common API key patterns
        for suffix in ["_API_KEY", "_KEY"]:
            env_var = f"{provider_prefix}{suffix}"
            api_key = os.getenv(env_var)
            if api_key:
                return api_key
        
        # Special case: Google service account
        if provider_prefix == "GOOGLE":
            creds_file = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
            if creds_file:
                return "service_account"  # Placeholder indicating creds exist
        
        return None
    
    def _extract_base_url(self, options: Dict[str, Any]) -> Optional[str]:
        """Extract base URL from options, handling various naming patterns."""
        for key in ["base_url", "chat_base_url", "stt_base_url", "tts_base_url", "ws_url", "url", "endpoint"]:
            if key in options and options[key]:
                return options[key]
        return None
    
    async def _test_websocket_connection(self, url: str, api_key: Optional[str] = None, timeout: float = 5.0) -> Dict[str, Any]:
        """Test websocket connectivity with smart header detection."""
        if not websockets:
            return {"healthy": False, "error": "websockets library not available", "details": {}}
        
        try:
            host = _probe_url(url).hostname.lower()
        except ValueError:
            return {"healthy": False, "error": "Invalid probe URL", "details": {}}
        headers = []
        if api_key and api_key != "service_account":
            scheme = "Token" if _provider_host(host, "deepgram.com") else "Bearer"
            headers.append(("Authorization", f"{scheme} {api_key}"))

        try:
            websocket = await asyncio.wait_for(
                _ProbeConnect(url, additional_headers=headers if headers else None),
                timeout=timeout
            )
            await websocket.close()
            return {"healthy": True, "error": None, "details": {"endpoint": url.split("?", 1)[0], "protocol": "websocket"}}
        except asyncio.TimeoutError:
            return {"healthy": False, "error": f"Connection timeout after {timeout}s", "details": {"endpoint": url.split("?", 1)[0]}}
        except Exception as exc:
            error_str = str(exc)
            if "401" in error_str or "Unauthorized" in error_str:
                detail = "Invalid API key"
            elif "400" in error_str or "Bad Request" in error_str:
                detail = "Invalid request parameters"
            elif "timeout" in error_str.lower():
                detail = "Connection timeout - service unreachable"
            elif "refused" in error_str.lower():
                detail = "Connection refused - service not running"
            else:
                detail = "WebSocket connection failed"
            return {"healthy": False, "error": detail, "details": {"endpoint": url.split("?", 1)[0]}}
    
    async def _test_http_connection(self, url: str, api_key: Optional[str] = None, timeout: float = 5.0) -> Dict[str, Any]:
        """Test HTTP/HTTPS connectivity with smart header detection."""
        if not aiohttp:
            return {"healthy": False, "error": "aiohttp library not available", "details": {}}
        
        try:
            parsed = _probe_url(url)
        except ValueError:
            return {"healthy": False, "error": "Invalid probe URL", "details": {}}
        host = parsed.hostname.lower()
        headers = {}
        if api_key and api_key != "service_account":
            scheme = "Token" if _provider_host(host, "deepgram.com") else "Bearer"
            headers["Authorization"] = f"{scheme} {api_key}"

        path = parsed.path.rstrip("/")
        if _provider_host(host, "openai.com") and path == "/v1":
            path += "/models"
        elif _provider_host(host, "deepgram.com") and not path.endswith("/projects"):
            path += "/v1/projects"
        elif host == "generativelanguage.googleapis.com" and not path.endswith("/models"):
            path += "/models"
        test_endpoint = parsed._replace(path=path).geturl() if path != parsed.path.rstrip("/") else url

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(test_endpoint, headers=headers, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    if 300 <= resp.status < 400:
                        return {"healthy": False, "error": "Probe redirects are not followed", "details": {"status": resp.status}}
                    if resp.status == 401:
                        return {"healthy": False, "error": "Invalid API key", "details": {"status": 401, "endpoint": test_endpoint.split("?", 1)[0]}}
                    elif resp.status == 403:
                        return {"healthy": False, "error": "API key lacks required permissions", "details": {"status": 403, "endpoint": test_endpoint.split("?", 1)[0]}}
                    elif resp.status == 405:
                        # Method not allowed - endpoint exists but requires POST (e.g., OpenAI TTS)
                        return {"healthy": True, "error": None, "details": {"status": 405, "endpoint": test_endpoint.split("?", 1)[0], "note": "Endpoint exists (requires POST)"}}
                    elif resp.status == 429:
                        # Rate limited but key is valid
                        return {"healthy": True, "error": None, "details": {"status": 429, "endpoint": test_endpoint.split("?", 1)[0], "note": "Rate limited but API key valid"}}
                    elif resp.status >= 400:
                        return {"healthy": False, "error": f"API error: HTTP {resp.status}", "details": {"status": resp.status, "endpoint": test_endpoint.split("?", 1)[0]}}
                    else:
                        return {"healthy": True, "error": None, "details": {"status": resp.status, "endpoint": test_endpoint.split("?", 1)[0], "protocol": "https"}}
        except asyncio.TimeoutError:
            return {"healthy": False, "error": f"Connection timeout after {timeout}s", "details": {"endpoint": test_endpoint.split("?", 1)[0]}}
        except Exception:
            return {"healthy": False, "error": "HTTP connection failed", "details": {"endpoint": test_endpoint.split("?", 1)[0]}}
    
    def _probe_key_binding_error(self, runtime, merged, *, url_key=None):
        """Keep inherited keys at their configured origin; explicit pairs may move.

        Check provenance before composed defaults turn an inherited credential
        into an apparently explicit probe key. This never changes call options.
        """
        runtime = runtime or {}
        if runtime.get("api_key") or not merged.get("api_key"):
            return None
        pipeline = getattr(self, "_pipeline_defaults", {}) or {}
        provider = vars(self._provider_defaults)
        baseline = self._compose_options({}) if pipeline.get("api_key") else provider
        if url_key is None:
            url_key = next((key for key in ("base_url", "chat_base_url", "stt_base_url", "tts_base_url", "ws_url", "url", "endpoint") if merged.get(key)), None)
        current = merged.get(url_key) if url_key else None
        original = baseline.get(url_key) or baseline.get("base_url")
        try:
            def origin(url):
                parsed = _probe_url(url)
                return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme in {"https", "wss"} else 80)
            if origin(current) == origin(original):
                return None
        except (ValueError, TypeError, AttributeError):
            pass
        return {"healthy": False, "error": "Explicit API key required when overriding the configured probe origin", "details": {}}

    async def validate_connectivity(self, options: Dict[str, Any]) -> Dict[str, Any]:
        """Smart generic validation that auto-detects URLs, credentials, and protocols.
        
        Primary providers (OpenAI, Deepgram, Local): Full connectivity testing
        Other providers (Google, etc.): Basic URL + credential validation only
        
        Returns dict with:
            - healthy: bool - Whether component is ready
            - error: str - Error message if unhealthy
            - details: Dict[str, Any] - Additional diagnostic info
        """
        component_key = getattr(self, "component_key", "")
        
        # Local components ALWAYS use local websocket - ignore any cloud URLs in options
        # This prevents local_llm from being validated against OpenAI when pipeline
        # options contain base_url for cloud providers
        if component_key.startswith("local_"):
            base_url = options.get("ws_url") or "ws://127.0.0.1:8765/ws"
            return await self._test_websocket_connection(base_url, api_key=None)
        
        # 1. Extract base URL from options for non-local components
        base_url = self._extract_base_url(options)
        
        if not base_url:
            return {
                "healthy": False,
                "error": "No base_url/ws_url configured in options",
                "details": {
                    "checked_keys": [
                        "base_url",
                        "chat_base_url",
                        "stt_base_url",
                        "tts_base_url",
                        "ws_url",
                        "url",
                        "endpoint",
                    ]
                },
            }
        
        try:
            parsed = _probe_url(base_url)
        except (ValueError, TypeError, AttributeError):
            return {"healthy": False, "error": "Invalid probe URL", "details": {}}
        provider = component_key.split("_")[0].lower()
        domains = {"openai": "openai.com", "deepgram": "deepgram.com"}
        # Explicit endpoint-bound keys support configured self-hosted services.
        # Environment credentials belong exclusively to their named provider.
        if provider in domains and not options.get("api_key") and not (
            _provider_host(parsed.hostname.lower(), domains[provider])
            and parsed.scheme in {"https", "wss"}
            and parsed.port in {None, 443}
        ):
            return {"healthy": False, "error": "Explicit API key required for custom probe endpoint", "details": {}}
        # 2. Auto-detect credentials
        api_key = self._auto_detect_credentials(options)
        
        # Check if credentials are required but missing
        if not component_key.startswith("local_") and not api_key:
            provider_prefix = component_key.split("_")[0].upper() if component_key else "UNKNOWN"
            return {"healthy": False, "error": f"No API credentials found (checked {provider_prefix}_API_KEY env var)", "details": {"component": component_key}}
        
        # 3. Determine validation depth based on provider priority
        provider_prefix = component_key.split("_")[0].lower() if component_key else ""
        is_primary = provider_prefix in ["openai", "deepgram", "local"]
        
        # For non-primary providers: Just validate URL format and credentials presence
        if not is_primary:
            # Basic validation: URL is valid and credentials exist
            if parsed.scheme in {"http", "https", "ws", "wss"}:
                return {
                    "healthy": True,
                    "error": None,
                    "details": {
                        "endpoint": base_url,
                        "validation_level": "basic",
                        "note": "URL format valid, credentials present (full connectivity test not performed)"
                    }
                }
            else:
                return {"healthy": False, "error": f"Invalid URL format: {base_url}", "details": {"url": base_url}}
        
        # 4. For primary providers: Full connectivity testing
        if parsed.scheme in {"ws", "wss"}:
            return await self._test_websocket_connection(base_url, api_key)
        elif parsed.scheme in {"http", "https"}:
            return await self._test_http_connection(base_url, api_key)
        else:
            return {"healthy": False, "error": f"Unknown protocol in URL: {base_url}", "details": {"url": base_url}}


class STTComponent(Component):
    """Speech-to-text component."""

    # Streaming adapters opt in explicitly. The engine must not infer support
    # from incidental method names because buffered-only adapters share this
    # base class.
    supports_streaming: bool = False

    @abstractmethod
    async def transcribe(
        self,
        call_id: str,
        audio_pcm16: bytes,
        sample_rate_hz: int,
        options: Dict[str, Any],
    ) -> str:
        """Return a transcript for the provided PCM16 audio buffer."""


class LLMComponent(Component):
    """Language model component."""

    # Override to True in adapters that implement real token-level streaming
    # via generate_stream(). The engine checks this to decide whether to use
    # the streaming overlap pipeline or the serial path.
    supports_streaming: bool = False

    def bind_tool_registry(self, registry: Any) -> None:
        """Bind the immutable tool registry captured for this pipeline call."""
        self._call_tool_registry = registry

    def tool_registry_or(self, fallback: Any) -> Any:
        """Return the per-call registry, or a compatibility fallback if unbound."""
        registry = getattr(self, "_call_tool_registry", None)
        return registry if registry is not None else fallback

    @abstractmethod
    async def generate(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
    ) -> Union[str, LLMResponse]:
        """Generate a response given transcript + context."""

    async def generate_stream(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
    ) -> AsyncIterator[str]:
        """Stream tokens one-by-one from the LLM.

        Default implementation yields the full response at once (no streaming).
        Override in adapters that support token-level streaming for lower latency.
        """
        result = await self.generate(call_id, transcript, context, options)
        text = result.text if isinstance(result, LLMResponse) else result
        yield text


class TTSComponent(Component):
    """Text-to-speech component."""

    # Adapters set this only when they can return native linear PCM suitable for
    # a 16 kHz AudioSocket call.  The engine uses the declaration to opt a
    # pipeline into wideband on a per-call basis; legacy 8 kHz options remain
    # untouched for adapters without an explicit declaration.
    # ``options`` may carry adapter-specific provider-request overrides (for
    # example Google/Azure source encoding and rate) in addition to the common
    # downstream ``encoding`` and ``sample_rate`` fields.
    wideband_output_format: Optional[Dict[str, Any]] = None

    @abstractmethod
    async def synthesize(
        self,
        call_id: str,
        text: str,
        options: Dict[str, Any],
    ) -> AsyncIterator[bytes]:
        """Yield audio frames (μ-law or PCM) for the supplied text."""

    # Adapters that hold one provider session open for a whole turn set this to
    # True and implement ``synthesize_stream``. The engine then feeds them text
    # as the LLM produces it, instead of waiting for each fragment to be
    # synthesised before consuming the next tokens.
    supports_text_stream: bool = False

    async def synthesize_stream(
        self,
        call_id: str,
        text_chunks: AsyncIterator[str],
        options: Dict[str, Any],
    ) -> AsyncIterator[bytes]:
        """Yield audio frames for a stream of text fragments (one turn).

        The default implementation synthesises each fragment in turn, so the
        engine can use a single code path for every adapter.
        """
        async for text in text_chunks:
            async for chunk in self.synthesize(call_id, text, options):
                yield chunk

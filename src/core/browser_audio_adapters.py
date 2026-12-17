"""Isolated provider instances for browser microphone tests."""

import asyncio
import copy
import json
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from src.audio.resampler import mulaw_to_pcm16le, resample_audio
from src.audio.transports.browser_test import AudioTestError
from src.config.provider_instances import provider_kind
from src.core.agent_test_turn import _resolve, _tool_definitions
from src.core.route_persona import render_persona

PROVIDER_STOP_TIMEOUT = 0.9
SOCKET_CLOSE_TIMEOUT = 0.3

SIMULATED = "not run in a test"


async def simulated_realtime_tool(kind, event, send, output, allowed):
    if kind == "google_live":
        calls = event.get("toolCall", {}).get("functionCalls", [])
    elif kind == "deepgram":
        calls = event.get("functions", [])
    else:
        calls = [event.get("item", {})]
    for call in calls[:12]:
        name = call.get("name")
        call_id = call.get("call_id") or call.get("id")
        output.control({"type": "would_call", "tool": name if name in allowed else "Unknown tool"})
        if kind == "google_live":
            await send(
                {
                    "toolResponse": {
                        "functionResponses": [
                            {"id": call_id, "name": name, "response": {"result": SIMULATED}}
                        ]
                    }
                }
            )
        elif kind == "deepgram":
            await send({"type": "FunctionCallResponse", "id": call_id, "name": name, "content": SIMULATED})
        else:
            await send(
                {
                    "type": "conversation.item.create",
                    "item": {"type": "function_call_output", "call_id": call_id, "output": SIMULATED},
                }
            )
            await send({"type": "response.create"})


def _private_provider(engine, name, kind, context, output):
    from src.providers.deepgram import DeepgramProvider
    from src.providers.google_live import GoogleLiveProvider
    from src.providers.grok import GrokProvider
    from src.providers.local import LocalProvider
    from src.providers.openai_realtime import OpenAIRealtimeProvider

    # Production subclasses own the wire/codec/ACK lifecycle. These instances have
    # no PBX event callback, gating manager, registry execution, session store or ARI client.
    allowed = set(context["tools"])

    class OpenAITools:
        async def _reconnect_with_backoff(self):
            # A browser test ends on a broken upstream connection. It never
            # retries the operator's paid session or the lost setup message.
            await self.on_event({"type": "ProviderDisconnected"})

        async def _handle_event(self, event):
            if event.get("type") == "error":
                error = event.get("error") or {}
                code = error.get("code")
                reasons = {
                    "model_not_found": "model not found",
                    "invalid_model": "invalid model",
                    "permission_denied": "permission denied",
                    "insufficient_quota": "insufficient quota",
                    "rate_limit_exceeded": "rate limit exceeded",
                    "invalid_api_key": "invalid API key",
                }
                if code in reasons:
                    await self.on_event({"type": "ProviderError", "diagnostic": reasons[code]})
                    return
            await super()._handle_event(event)

        async def _handle_function_call(self, event):
            await simulated_realtime_tool(kind, event, self._send_json, output, allowed)

        async def send_browser_pcm(self, pcm):
            # Browser capture already applies acoustic echo cancellation; continue
            # sending PCM during playback so server VAD can detect an interruption.
            await self._send_audio_to_openai(pcm)

    class BrowserOpenAI(OpenAITools, OpenAIRealtimeProvider):
        pass

    class BrowserGrok(OpenAITools, GrokProvider):
        pass

    class BrowserDeepgram(DeepgramProvider):
        settings_failed = False

        def _schedule_settings_failure_stop(self):
            # The native client has exhausted its settings exchange. Wake our
            # readiness waiter before its asynchronous stop clears the socket.
            self.settings_failed = True
            if self._ack_event is not None:
                self._ack_event.set()
            super()._schedule_settings_failure_stop()

        async def _handle_function_call(self, event):
            async def send(payload):
                await self.websocket.send(json.dumps(payload))

            await simulated_realtime_tool(kind, event, send, output, allowed)

    class BrowserGoogle(GoogleLiveProvider):
        async def _handle_tool_call(self, event, *, audio_origin=None):
            # The scheduler supplies the farewell origin for hangup. Browser
            # tests only simulate the result and never drain or end a PBX call.
            await simulated_realtime_tool(kind, event, self._send_message, output, allowed)

    template = engine.providers.get(name)
    if template is None:
        raise AudioTestError("This provider is unavailable. Use the typed test or check provider settings.")
    config = copy.deepcopy(template.config)

    async def detached(event):
        pass

    if kind in {"deepgram", "google_live", "grok", "openai_realtime"}:
        if context.get("prompt") is not None:
            config.instructions = context["prompt"]
        if context.get("greeting") is not None:
            config.greeting = context["greeting"]
    if kind == "deepgram":
        return BrowserDeepgram(config, copy.deepcopy(template.llm_config), detached)
    if kind in {"grok", "openai_realtime"}:
        wire_rate = 24000 if kind == "openai_realtime" else 16000
        config.provider_input_encoding = "linear16"
        config.provider_input_sample_rate_hz = wire_rate
        config.output_encoding = "linear16"
        config.output_sample_rate_hz = wire_rate
        config.target_encoding = "linear16"
        config.target_sample_rate_hz = 16000
    if kind == "grok":
        config.extra_tools = []
    cls = {
        "grok": BrowserGrok,
        "openai_realtime": BrowserOpenAI,
        "google_live": BrowserGoogle,
        "local": LocalProvider,
    }.get(kind)
    if cls is None:
        raise AudioTestError("This provider cannot run an isolated audio session. Use the typed test.")
    instance = cls(config, detached)
    if kind == "local":
        if getattr(config, "mode", "full") != "full":
            raise AudioTestError(
                "This local provider runs transcription only. Choose its configured pipeline or use the typed test."
            )
        instance.set_input_mode("pcm16_16k")
        instance.set_initial_greeting(context.get("greeting"))
    return instance


class RealtimeAudio:
    def __init__(self, provider, name, kind, key, context, output, *, timeout=8):
        self.provider = provider
        self.name = name
        self.kind = kind
        self.key = key
        self.context = context
        self.output = output
        self.timeout = timeout
        self.input_state = self.output_state = None
        self.provider.on_event = self.event
        self.failed = False
        self.failure_reason = None
        self.playing = False
        self.vad = None
        if kind == "local":
            from src.core.vad_manager import EnhancedVADManager

            self.vad = EnhancedVADManager()
            self.vad_pending = bytearray()

    async def start(self):
        config = self.provider.config
        model = config.get("model") if isinstance(config, dict) else getattr(config, "model", None)
        model = model or getattr(config, "llm_model", None) or self.kind
        label = f"{self.name} ({model})"
        try:
            async with asyncio.timeout(self.timeout):
                await self.provider.start_session(self.key, context=self.context)
                if self.kind in {"openai_realtime", "grok"}:
                    await self.provider._session_ack_event.wait()
                elif self.kind == "deepgram":
                    await self.provider._ack_event.wait()
                    if getattr(self.provider, "settings_failed", False):
                        raise AudioTestError(f"{label}: provider rejected the session settings.")
                elif self.kind == "google_live":
                    while not self.provider._setup_complete and not self.failed:
                        await asyncio.sleep(0.025)
                # Local start_session itself requires confirmed per-session settings.
                if self.failed:
                    raise AudioTestError(f"{label}: {self.failure_reason or 'disconnected during setup'}.")
        except TimeoutError:
            raise AudioTestError(
                f"{label} did not acknowledge session setup within eight seconds."
            ) from None
        except Exception as exc:
            if isinstance(exc, AudioTestError):
                raise
            raise AudioTestError(
                f"{label} could not establish a session. Check the model and provider configuration."
            ) from None
        self.output.control(
            {
                "type": "provider",
                "provider": self.name,
                "model": model or self.kind,
                "verified": self.kind == "openai_realtime"
                and model == "gpt-realtime-2.1-mini"
                and urlsplit(getattr(config, "base_url", "") or "").hostname == "api.openai.com",
            }
        )

    def _fail(self, reason):
        if self.failed:
            return
        self.failed = True
        self.failure_reason = reason
        self.output.fail(f"{self.name}: {reason}.")
        for name in ("_ack_event", "_session_ack_event"):
            ack = getattr(self.provider, name, None)
            if ack is not None:
                ack.set()

    async def event(self, event):
        try:
            await self._handle(event)
        except AudioTestError as exc:
            # A native receive loop may suppress exceptions from its callback.
            self._fail(str(exc).rstrip("."))
        except Exception:
            self._fail("provider returned an invalid event")

    async def _handle(self, event):
        kind = event.get("type")
        if kind == "AgentAudio":
            pcm = event.get("data") or b""
            encoding = str(event.get("encoding") or "").lower()
            if encoding in {"mulaw", "ulaw", "g711_ulaw", "mu-law"}:
                pcm = mulaw_to_pcm16le(pcm)
            elif encoding not in {"pcm16", "linear16", "slin16", "s16le", "pcm16le"}:
                raise AudioTestError("The provider returned an unsupported audio format.")
            rate = int(event.get("sample_rate") or 0)
            if not 8000 <= rate <= 96000:
                raise AudioTestError("The provider returned an unsupported sample rate.")
            pcm, self.output_state = resample_audio(pcm, rate, 16000, state=self.output_state)
            self.playing = True
            self.output.audio(pcm)
        elif kind == "AgentAudioDone":
            self.playing = False
        elif kind in {"ProviderBargeIn", "UserStartedSpeaking", "PlaybackInterrupted"}:
            self.output_state = None
            self.output.interrupt()
        elif kind == "ToolCall":
            for call in (event.get("tool_calls") or [])[:12]:
                name = call.get("name")
                self.output.control(
                    {
                        "type": "would_call",
                        "tool": name if name in self.context["tools"] else "Unknown tool",
                    }
                )
                await self.provider.send_tool_result(
                    call.get("id"), SIMULATED, call_id=self.key, tool_name=name
                )
        elif kind in {"ProviderDisconnected", "ProviderError"}:
            diagnostic = event.get("diagnostic")
            if diagnostic not in {
                "model not found", "invalid model", "permission denied", "insufficient quota",
                "rate limit exceeded", "invalid API key",
            }:
                diagnostic = "provider disconnected" if kind == "ProviderDisconnected" else "provider reported an error"
            self._fail(diagnostic)

    async def audio(self, data):
        if self.vad is not None:
            self.vad_pending.extend(data)
            while len(self.vad_pending) >= 640:
                frame = bytes(self.vad_pending[:640])
                del self.vad_pending[:640]
                if (await self.vad.process_frame(self.key, frame, 16000)).is_speech and self.playing:
                    self.playing = False
                    self.output.interrupt()
                    await self.provider.notify_barge_in(self.key, rollback_assistant=True)
        rate = 16000
        if self.kind in {"openai_realtime", "grok"}:
            rate = int(self.provider.config.provider_input_sample_rate_hz)
            data, self.input_state = resample_audio(data, 16000, rate, state=self.input_state)
            if hasattr(self.provider, "send_browser_pcm"):
                await self.provider.send_browser_pcm(data)
                return
        await self.provider.send_audio(data, sample_rate=rate, encoding="linear16")

    async def close(self):
        # Several providers clear their socket reference while stopping.
        socket = getattr(self.provider, "websocket", None)
        transport = getattr(socket, "transport", None)
        try:
            async with asyncio.timeout(PROVIDER_STOP_TIMEOUT):
                pending = getattr(self.provider, "_settings_failure_stop_task", None)
                if pending is not None and not pending.done():
                    await pending
                elif self.kind == "local":
                    await self.provider.close()
                else:
                    await self.provider.stop_session()
        except asyncio.CancelledError:
            if transport is not None:
                transport.abort()
            raise
        except Exception:
            if socket is not None:
                try:
                    async with asyncio.timeout(SOCKET_CLOSE_TIMEOUT):
                        await socket.close()
                except asyncio.CancelledError:
                    if transport is not None:
                        transport.abort()
                    raise
                except Exception:
                    if transport is not None:
                        transport.abort()


class BrowserAudioAdapter:
    def __init__(self, engine, subject, key, output):
        self.engine = engine
        self.subject = subject
        self.key = key
        self.output = output
        self.driver = None

    async def start(self):
        before = time.monotonic()
        context, name, provider, pipeline = await asyncio.to_thread(_resolve, self.engine, self.subject)
        persona = render_persona(
            self.engine.config,
            context,
            provider,
            pipeline,
            SimpleNamespace(call_id=self.key, context_name=name, caller_name=None, caller_number=None),
        )
        tools = list(_tool_definitions(self.engine, context))
        options = {
            "prompt": persona.prompt,
            "instructions": persona.prompt,
            "greeting": persona.greeting,
            "voice": context.voice,
            "tools": tools,
        }
        self.output.control(
            {
                "type": "trace",
                "step": "resolve",
                "detail": "Agent and route",
                "ms": round((time.monotonic() - before) * 1000),
            }
        )
        if pipeline:
            from src.core.browser_pipeline_audio import BrowserPipelineAudio

            self.driver = BrowserPipelineAudio(self.engine, pipeline, self.key, options, self.output)
        else:
            kind = provider_kind(provider, self.engine.config.providers[provider])
            if kind == "elevenlabs_agent":
                raise AudioTestError(
                    "This hosted agent controls its tools in ElevenLabs. The browser test cannot disable them. Use the typed test."
                )
            instance = _private_provider(self.engine, provider, kind, options, self.output)
            self.driver = RealtimeAudio(instance, provider, kind, self.key, options, self.output)
        before = time.monotonic()
        await self.driver.start()
        self.output.control(
            {
                "type": "trace",
                "step": "setup",
                "detail": "Audio session ready",
                "ms": round((time.monotonic() - before) * 1000),
            }
        )

    async def audio(self, data):
        await self.driver.audio(data)

    async def close(self):
        if self.driver is not None:
            await self.driver.close()

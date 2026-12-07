import asyncio
import base64
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from src.audio.transports.browser_test import BrowserOutput
from src.config import (
    DeepgramProviderConfig,
    GoogleProviderConfig,
    GrokProviderConfig,
    LLMConfig,
    OpenAIRealtimeProviderConfig,
)
from src.core.browser_audio_adapters import _private_provider, RealtimeAudio


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["openai_realtime", "grok", "google_live", "deepgram"])
async def test_native_wire_setup_and_audio_on_an_isolated_listener(kind, monkeypatch):
    frames = []
    sent = asyncio.Event()
    closed = asyncio.Event()

    async def peer(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if kind in {"openai_realtime", "grok"}:
            await ws.send_json({"type": "session.created", "session": {}})
        elif kind == "deepgram":
            await ws.send_json({"type": "Welcome"})
        try:
            async for msg in ws:
                if isinstance(msg.data, bytes):
                    frames.append(msg.data)
                    sent.set()
                    await ws.send_bytes(b"\x15\x25" * 320)
                    continue
                event = msg.json()
                if event.get("type") == "session.update":
                    protocol = event["session"]["audio"]["input"]["format"]
                    assert protocol["type"] == "audio/pcm" and protocol["rate"] in (16000, 24000)
                    await ws.send_json({"type": "session.updated", "session": event["session"]})
                elif event.get("type") == "Settings":
                    await ws.send_json({"type": "SettingsApplied"})
                elif "setup" in event:
                    await ws.send_json({"setupComplete": {}})
                elif event.get("type") == "input_audio_buffer.append":
                    frames.append(base64.b64decode(event["audio"]))
                    sent.set()
                    await ws.send_json({"type": "response.created", "response": {"id": "fixture-turn"}})
                    await ws.send_json(
                        {
                            "type": "response.output_audio.delta",
                            "delta": base64.b64encode(b"\x15\x25" * 480).decode(),
                        }
                    )
                elif "realtimeInput" in event:
                    block = event["realtimeInput"]
                    audio = block.get("audio") or (block.get("mediaChunks") or [{}])[0]
                    if audio.get("data"):
                        frames.append(base64.b64decode(audio["data"]))
                        sent.set()
                        await ws.send_json(
                            {
                                "serverContent": {
                                    "modelTurn": {
                                        "parts": [
                                            {
                                                "inlineData": {
                                                    "mimeType": "audio/pcm;rate=24000",
                                                    "data": base64.b64encode(b"\x15\x25" * 480).decode(),
                                                }
                                            }
                                        ]
                                    }
                                }
                            }
                        )
        finally:
            closed.set()
        return ws

    app = web.Application()
    app.router.add_get("/audio", peer)
    async with TestServer(app) as server:
        url = str(server.make_url("/audio")).replace("http:", "ws:", 1)
        import websockets
        from urllib.parse import urlsplit

        real_connect = websockets.connect

        def fixture_only(destination, **options):
            assert urlsplit(destination).netloc == urlsplit(url).netloc
            return real_connect(destination, proxy=None, **options)

        monkeypatch.setattr(websockets, "connect", fixture_only)
        kwargs = {"api_key": "fixture-only"}
        if kind in {"grok", "openai_realtime"}:
            cls = GrokProviderConfig if kind == "grok" else OpenAIRealtimeProviderConfig
            config = cls(**kwargs, base_url=url, greeting="", turn_detection={})
        elif kind == "deepgram":
            config = DeepgramProviderConfig(**kwargs, voice_agent_base_url=url)
        else:
            config = GoogleProviderConfig(**kwargs, websocket_endpoint=url, greeting="")
        template = SimpleNamespace(config=config, llm_config=LLMConfig())
        context = {"tools": [], "prompt": "Answer briefly."}
        output = BrowserOutput()
        native = _private_provider(
            SimpleNamespace(providers={"demo": template}), "demo", kind, context, output
        )
        driver = RealtimeAudio(native, "demo", kind, "browser-fixture", context, output)
        try:
            await driver.start()
            for _ in range(16):
                await driver.audio(b"\x01\x02" * 320)
                await asyncio.sleep(0.01)
                if output.frames:
                    break
            await asyncio.wait_for(sent.wait(), 1)
            async with asyncio.timeout(2):
                while not any(any(chunk) for chunk in output.frames):
                    await asyncio.sleep(0.01)
            assert any(frames[0])
        finally:
            await driver.close()
        await asyncio.wait_for(closed.wait(), 1)

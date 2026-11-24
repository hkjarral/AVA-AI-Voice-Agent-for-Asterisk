"""A modular STT/LLM/TTS conversation using private adapter and VAD state."""

import asyncio
import json
import time
from collections import deque

from src.audio.transports.browser_test import AudioTestError
from src.core.browser_audio_adapters import SIMULATED
from src.core.vad_manager import EnhancedVADManager


class BrowserPipelineAudio:
    def __init__(self, engine, pipeline, key, context, output):
        self.key = key
        self.name = pipeline
        self.output = output
        self.context = context
        # Build new components without entering the production call-assignment map.
        self.route = engine.pipeline_orchestrator._build_resolution(
            key, pipeline, engine.config.pipelines[pipeline]
        )
        self.vad = EnhancedVADManager()
        self.pending = bytearray()
        self.speech = bytearray()
        self.preroll = deque(maxlen=5)
        self.history = []
        self.turn = None
        self.results = None
        self.opened = []
        self.streaming = (
            bool(self.route.stt_options.get("streaming"))
            or self.route.stt_adapter.__class__.__name__ == "DeepgramFluxSTTAdapter"
        )

    async def start(self):
        r = self.route
        r.stt_options.update({"sample_rate": 16000, "encoding": "linear16"})
        r.llm_options.update({"system_prompt": self.context.get("prompt"), "tools": self.context["tools"]})
        fmt = {"encoding": "linear16", "sample_rate": 16000}
        r.tts_options.update(
            {
                "target_encoding": "linear16",
                "target_sample_rate_hz": 16000,
                "format": fmt,
                "target_format": fmt,
            }
        )
        if self.context.get("voice"):
            r.tts_options["voice"] = self.context["voice"]
        async with asyncio.timeout(8):
            for component, options in (
                (r.stt_adapter, r.stt_options),
                (r.llm_adapter, r.llm_options),
                (r.tts_adapter, r.tts_options),
            ):
                self.opened.append(component)
                await component.start()
                await component.open_call(self.key, options)
            if self.streaming:
                await r.stt_adapter.start_stream(
                    self.key, r.stt_options, sample_rate_hz=16000, fmt="pcm16_16k"
                )
                self.results = self._watch(self._read_results())
        self.output.control(
            {"type": "provider", "provider": self.name, "model": "Modular pipeline", "verified": False}
        )
        if self.context.get("greeting"):
            self.turn = self._watch(self._speak(self.context["greeting"]))

    def _watch(self, coroutine):
        task = asyncio.create_task(coroutine)

        def finished(done):
            if not done.cancelled() and done.exception() is not None:
                self.output.fail("The pipeline could not finish its audio turn.")

        task.add_done_callback(finished)
        return task

    async def _read_results(self):
        async for text in self.route.stt_adapter.iter_results(self.key):
            if isinstance(text, str) and text.strip():
                await self._interrupt()
                self.turn = self._watch(self._reply(text))

    async def _interrupt(self):
        if self.turn is not None and not self.turn.done():
            self.turn.cancel()
            await asyncio.gather(self.turn, return_exceptions=True)
        self.output.interrupt()

    async def audio(self, data):
        if self.streaming:
            await self.route.stt_adapter.send_audio(self.key, data, fmt="pcm16_16k")
        self.pending.extend(data)
        while len(self.pending) >= 640:
            frame = bytes(self.pending[:640])
            del self.pending[:640]
            vad = await self.vad.process_frame(self.key, frame, 16000)
            if vad.is_speech:
                if not self.speech:
                    await self._interrupt()
                    self.speech.extend(b"".join(self.preroll))
                    self.preroll.clear()
                if len(self.speech) >= 20 * 32000:
                    raise AudioTestError(
                        "The audio test reached its twenty-second limit for one utterance."
                    )
                self.speech.extend(frame)
            elif self.speech:
                if not self.streaming:
                    self.turn = self._watch(self._transcribe(bytes(self.speech)))
                self.speech.clear()
            else:
                self.preroll.append(frame)

    async def _transcribe(self, pcm):
        before = time.monotonic()
        text = await self.route.stt_adapter.transcribe(self.key, pcm, 16000, self.route.stt_options)
        self._trace("stt", "Speech recognition", before)
        if text:
            await self._reply(text)

    def _trace(self, step, detail, before):
        self.output.control(
            {
                "type": "trace",
                "step": step,
                "detail": detail,
                "ms": round((time.monotonic() - before) * 1000),
            }
        )

    async def _reply(self, text):
        before = time.monotonic()
        history = [*self.history[-24:], {"role": "user", "content": text[:8000]}]
        messages = (
            [{"role": "system", "content": self.context["prompt"]}] if self.context.get("prompt") else []
        ) + history
        component = self.route.llm_adapter
        reply = await component.generate(self.key, text, {"messages": messages}, self.route.llm_options)
        calls = getattr(reply, "tool_calls", [])
        if calls:
            if len(calls) > 12:
                raise AudioTestError("The pipeline requested too many tools.")
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {
                                "name": c["name"],
                                "arguments": json.dumps(c.get("arguments", {})),
                            },
                        }
                        for c in calls
                    ],
                }
            )
            for call in calls:
                name = call.get("name")
                self.output.control(
                    {
                        "type": "would_call",
                        "tool": name if name in self.context["tools"] else "Unknown tool",
                    }
                )
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": SIMULATED})
            reply = await component.generate(
                self.key, "", {"messages": messages}, {**self.route.llm_options, "tools": []}
            )
        answer = reply if isinstance(reply, str) else reply.text
        self._trace("model", "Language model", before)
        if answer:
            self.history = [*history, {"role": "assistant", "content": answer[:8000]}]
            await self._speak(answer)

    async def _speak(self, text):
        before = time.monotonic()
        async for chunk in self.route.tts_adapter.synthesize(self.key, text, self.route.tts_options):
            for offset in range(0, len(chunk), 640):
                frame = chunk[offset : offset + 640]
                self.output.audio(frame)
                await asyncio.sleep(len(frame) / 32000)
        self._trace("tts", "Spoken reply", before)

    async def close(self):
        tasks = [task for task in (self.turn, self.results) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        async def release(component):
            try:
                await component.close_call(self.key)
            finally:
                await component.stop()

        await asyncio.gather(*(release(c) for c in reversed(self.opened)), return_exceptions=True)

"""A bounded, provider-free diagnostic on a pair of Asterisk Local channels."""

import asyncio
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
import json
import logging
import re
from types import SimpleNamespace
from uuid import uuid4

from aiohttp import web
import numpy as np

from src.audio.transports.codec import encode_wire_audio
from src.pbx_contexts import context_name

_SLUG = re.compile(r"[A-Za-z0-9_-]{1,64}")
_RESERVED = re.compile(r"ava-selftest-[0-9a-f]{32}-(route|echo|media)")
_RATES = {8000, 12000, 16000, 24000, 32000, 44100, 48000}
_FREQUENCIES = (700, 1300)


def marker_pcm(rate):
    if rate not in _RATES:
        raise ValueError("unsupported_rate")
    t = np.arange(rate // 2) / rate
    return (
        np.concatenate([7000 * np.sin(2 * np.pi * freq * t) for freq in _FREQUENCIES])
        .astype("<i2")
        .tobytes()
    )


def marker_detected(raw, rate):
    """Look for two ordered, sustained tone bursts in a bounded three-second capture."""
    if rate not in _RATES or len(raw) % 2 or len(raw) > 6 * rate:
        return False
    width = rate // 25
    samples = np.frombuffer(raw, dtype="<i2").astype(float)
    if len(samples) < width * 16:
        return False
    chunks = samples[: len(samples) // width * width].reshape(-1, width)
    bins = np.abs(np.fft.rfft(chunks, axis=1)) ** 2
    total = bins.sum(axis=1)
    tones = [
        ((total > width**2 * 20**2) & (bins[:, round(freq * width / rate)] > total * 0.70))
        for freq in _FREQUENCIES
    ]

    def runs(tone):
        return np.flatnonzero(np.convolve(tone.astype(int), np.ones(8, dtype=int), mode="valid") == 8)

    return any(8 <= second - first <= 18 for first in runs(tones[0]) for second in runs(tones[1]))


def reserved(channel_id):
    return isinstance(channel_id, str) and _RESERVED.fullmatch(channel_id) is not None


def observation(status, detail):
    return {"status": status, "detail": detail}


@dataclass
class Run:
    agent: str
    id: str = field(default_factory=lambda: uuid4().hex)
    route: dict = field(default_factory=lambda: observation("unknown", "Waiting for the agent route."))
    audio: dict = field(default_factory=lambda: observation("unknown", "Waiting for the audio check."))
    arrived: asyncio.Event = field(default_factory=asyncio.Event)
    media_entered: asyncio.Event = field(default_factory=asyncio.Event)
    connected: asyncio.Event = field(default_factory=asyncio.Event)
    cleanup: dict = field(default_factory=lambda: observation("unknown", "Waiting for cleanup."))
    releasing: bool = False
    bridge: str | None = None
    audio_uuid: str | None = None
    conn_id: str | None = None
    rate: int = 0
    receiving: bool = False
    received: bytearray = field(default_factory=bytearray, repr=False)
    finished: bool = False

    def channel(self, role):
        return f"ava-selftest-{self.id}-{role}"

    def report(self):
        return {
            "test_run_id": self.id,
            "route_reached": self.route.copy(),
            "test_audio_exchanged": self.audio.copy(),
            "cleanup": self.cleanup.copy(),
            "finished": self.finished,
        }


class SelfTests:
    """SessionStore-owned diagnostics, distinct from billable caller sessions."""

    def __init__(self, *, route_timeout=15):
        self.route_timeout = route_timeout
        self.current = None
        self._results = deque(maxlen=32)
        self._task = None

    def start(self, engine, agent):
        if not isinstance(agent, str) or not _SLUG.fullmatch(agent):
            raise ValueError("invalid_agent")
        if self.current is not None:
            raise ValueError("busy")
        run = Run(agent)
        self.current = run
        self._task = asyncio.create_task(self._execute(engine, run))
        return run.id

    def get(self, key):
        if self.current and self.current.id == key:
            return self.current.report()
        return next((r for r in self._results if r["test_run_id"] == key), None)

    async def wait(self):
        if self._task:
            await self._task

    async def close(self):
        if self._task and not self._task.done():
            run = self.current
            if not run.releasing:
                self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            if self.current is run:
                # Cancellation before the task got its first event-loop turn.
                run.route = observation("unknown", "The engine stopped before originating.")
                run.cleanup = observation("pass", "No channel was created.")
                self._finish(run)

    def _finish(self, run):
        run.finished = True
        self._results.appendleft(run.report())
        self.current = None

    def stasis(self, channel):
        channel_id = channel.get("id")
        if not reserved(channel_id):
            return False
        run = self.current
        if run and channel_id == run.channel("route"):
            destination = channel.get("dialplan") or {}
            if (
                destination.get("context") == context_name(run.agent)
                and destination.get("exten") == "s"
                and channel.get("name", "").startswith("Local/s@" + context_name(run.agent) + "-")
            ):
                run.arrived.set()
        if run and channel_id == run.channel("media"):
            run.media_entered.set()
        return True

    def bind_socket(self, conn, identifier):
        run = self.current
        if not run or not run.audio_uuid or identifier != run.audio_uuid or run.conn_id is not None:
            return False
        run.conn_id = conn
        run.connected.set()
        return True

    def receive(self, identifier, pcm, rate):
        run = self.current
        if not run or identifier not in (run.channel("route"), run.conn_id) or identifier is None:
            return False
        if run.receiving and rate in _RATES and len(pcm) % 2 == 0:
            if run.rate == rate:
                room = 6 * rate - len(run.received)
                run.received.extend(pcm[:room])
        return True

    async def _execute(self, engine, run):
        ari = engine.ari_client
        runtime = getattr(getattr(engine, "call_media_lifecycle", None), "runtime", None)
        try:
            async with asyncio.timeout(self.route_timeout):
                response = await ari.send_command(
                    "POST",
                    "channels",
                    params={
                        "endpoint": f"Local/s@{context_name(run.agent)}/n",
                        "context": "ava-selftest",
                        "extension": "s",
                        "priority": 1,
                        "timeout": 15,
                        "channelId": run.channel("echo"),
                        "otherChannelId": run.channel("route"),
                    },
                    data={"variables": {"__AVA_SELFTEST_ID": run.id, "TIMEOUT(absolute)": "30"}},
                )
                if not response.get("id"):
                    run.route = observation("fail", "Asterisk declined the local originate.")
                    return
                await run.arrived.wait()
                for key, expected in (("AVA_SELFTEST_ID", run.id), ("AI_AGENT", run.agent)):
                    value = await ari.send_command(
                        "GET", f"channels/{run.channel('route')}/variable", params={"variable": key}
                    )
                    if value.get("value") != expected:
                        run.route = observation(
                            "fail", "The local channel did not identify the requested agent and test."
                        )
                        return
            run.route = observation("pass", "The local channel reached the requested agent in Stasis.")
            if not runtime or runtime.kind not in ("audiosocket", "externalmedia"):
                run.audio = observation(
                    "unknown", "The selected transport has no supported audio self-test."
                )
                return
            async with asyncio.timeout(10):
                await self._media(ari, runtime, run)
        except TimeoutError:
            if run.route["status"] != "pass":
                run.route = observation(
                    "fail", "The local agent route did not arrive within the time limit."
                )
            else:
                run.audio = observation(
                    "fail", "The selected transport did not return the marker in time."
                )
        except Exception as exc:
            logging.getLogger(__name__).warning("PBX self-test operation failed (%s)", type(exc).__name__)
            if run.route["status"] == "pass":
                run.audio = observation("fail", "The diagnostic media path could not be established.")
            else:
                run.route = observation("fail", "The local originate could not be verified.")
        finally:
            if run.route["status"] != "pass":
                run.audio = observation("unknown", "The agent route was not verified.")
            run.receiving = False
            run.releasing = True
            run.received.clear()
            calls = [
                ari.send_command("DELETE", f"channels/{run.channel(role)}", tolerate_statuses=[404])
                for role in ("route", "echo", "media")
            ]
            if run.bridge:
                calls.append(
                    ari.send_command("DELETE", f"bridges/{run.bridge}", tolerate_statuses=[404])
                )
            resources = len(calls)
            if runtime and runtime.kind in ("externalmedia", "audiosocket"):
                calls.append(runtime.close_call(run.channel("route"), connection_id=run.conn_id))
            try:
                async with asyncio.timeout(3):
                    replies = await asyncio.gather(*calls, return_exceptions=True)
                released = all(
                    isinstance(r, dict) and r.get("status") in (200, 204, 404)
                    for r in replies[:resources]
                )
                if released and not any(isinstance(r, BaseException) for r in replies[resources:]):
                    run.cleanup = observation("pass", "Diagnostic resources were released.")
                else:
                    run.cleanup = observation("unknown", "Asterisk could not confirm complete cleanup.")
            except TimeoutError:
                run.cleanup = observation("unknown", "Cleanup did not finish within the time limit.")
            finally:
                self._finish(run)

    async def _media(self, ari, runtime, run):
        route, media = run.channel("route"), run.channel("media")
        request = await runtime.prepare_call(SimpleNamespace(call_id=route))
        is_rtp = runtime.kind == "externalmedia"
        if is_rtp and runtime.server.codec != "ulaw":
            run.audio = observation(
                "unknown", "This ExternalMedia wire codec is not verified for the self-test."
            )
            return
        rate = 8000 if is_rtp else request.sample_rate
        if rate not in _RATES:
            run.audio = observation("unknown", "This sample rate has no supported self-test.")
            return
        run.bridge = await ari.create_bridge("mixing,proxy_media")
        if not run.bridge:
            raise RuntimeError
        await ari.answer_channel(route)
        if not await ari.add_channel_to_bridge(run.bridge, route):
            raise RuntimeError
        # The media channel has its own lifetime. If the engine exits, the Local
        # pair times out independently and cannot release an orphaned RTP leg.
        timeout_vars = {"TIMEOUT(absolute)": "30"}
        if is_rtp:
            response = await ari.create_external_media_channel(
                **request.ari_params, channel_id=media, variables=timeout_vars
            )
        else:
            run.audio_uuid = request.correlation_id
            response = await ari.send_command(
                "POST",
                "channels",
                params={**request.ari_params, "channelId": media},
                data={**request.ari_data, "variables": {**request.ari_data["variables"], **timeout_vars}},
            )
        if not response or response.get("id") != media:
            raise RuntimeError
        await run.media_entered.wait()
        if not await ari.add_channel_to_bridge(run.bridge, media):
            raise RuntimeError
        if is_rtp:
            # Seed the real runtime's locked peer using silence from this owned media leg.
            await ari.send_command("POST", f"channels/{media}/silence")
            while not runtime.server.has_remote_endpoint(route):
                await asyncio.sleep(0.025)
            await ari.send_command("DELETE", f"channels/{media}/silence")
        else:
            await run.connected.wait()
        run.rate = runtime.server.sample_rate if is_rtp else rate
        run.receiving = True
        tone = marker_pcm(rate)
        stride = rate // 50 * 2
        loop = asyncio.get_running_loop()
        started = loop.time()
        for index in range(50):
            await asyncio.sleep(max(0, started + index * 0.02 - loop.time()))
            chunk = tone[index * stride : (index + 1) * stride]
            if is_rtp:
                sent = await runtime.server.send_audio(route, encode_wire_audio(chunk, "ulaw"))
            else:
                sent = await runtime.server.send_audio(
                    run.conn_id, chunk, encoding=request.codec, sample_rate=rate
                )
            if not sent:
                raise RuntimeError
        await asyncio.sleep(max(0, started + 3 - loop.time()))
        run.receiving = False
        if await asyncio.to_thread(marker_detected, bytes(run.received), run.rate):
            run.audio = observation(
                "pass", "The engine received the ordered marker back on the selected transport."
            )
        else:
            run.audio = observation("fail", "The ordered marker was absent from the returned audio.")

    async def handle(self, engine, request, raw):
        if request.method == "GET":
            result = self.get(request.match_info["id"])
            return web.json_response(result or {"error": "not_found"}, status=200 if result else 404)
        if len(raw) > 256:
            return web.json_response({"error": "invalid_agent"}, status=400)
        try:
            data = json.loads(raw)
            if (
                not isinstance(data, dict)
                or set(data) != {"agent"}
                or not isinstance(data["agent"], str)
                or not _SLUG.fullmatch(data["agent"])
            ):
                raise ValueError
        except (ValueError, UnicodeError):
            return web.json_response({"error": "invalid_agent"}, status=400)
        agent = data["agent"]
        try:
            active = await asyncio.to_thread(
                engine.transport_orchestrator.agent_store.has_active_slug, agent
            )
        except Exception:
            return web.json_response({"error": "agent_store_unavailable"}, status=503)
        if not active:
            return web.json_response({"error": "agent_not_found"}, status=404)
        try:
            run_id = self.start(engine, agent)
        except ValueError:
            return web.json_response({"error": "busy"}, status=409)
        return web.json_response({"test_run_id": run_id}, status=202)

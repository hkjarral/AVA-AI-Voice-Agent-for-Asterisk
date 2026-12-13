"""Synthetic caller. Only run in the disposable, network-none pilot container."""

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path

import numpy as np
import yaml

from src.config import LocalProviderConfig
from src.core.call_stages import compute_stages
from src.core.pbx_selftest import marker_detected, marker_pcm
from src.pipelines.local import LocalSTTAdapter, LocalTTSAdapter

UUID = uuid.UUID("86b80ae9-e593-4220-8da0-a897412fd832")
CONFIG = Path("/app/config/ai-agent.yaml")
SILENCE = bytes(320)


def ast(command):
    return subprocess.check_output(
        ["/usr/sbin/asterisk", "-C", "/app/pbx/asterisk.conf", "-rx", command],
        env=dict(os.environ, LD_LIBRARY_PATH="/pbxlib"),
        text=True,
        timeout=3,
    )


def idle(transport):
    with urllib.request.urlopen("http://127.0.0.1:15000/health", timeout=3) as response:
        health = json.load(response)
    # /health has a placeholder for active_playbacks. Ask SessionStore directly.
    with urllib.request.urlopen("http://127.0.0.1:15000/sessions/stats", timeout=3) as response:
        stats = json.load(response)
    return (
        health["status"] == "healthy"
        and health["ari_connected"]
        and health["audio_transport"] == transport
        and all(
            type(stats[key]) is int and stats[key] == 0
            for key in ("active_calls", "active_playbacks", "provider_sessions")
        )
        and health["audiosocket"]["active_connections"] == 0
        and health["pipelines"]["local_hybrid"]["healthy"]
        and health["pipelines"]["local_hybrid"]["tools"] == []
        and (
            health["audiosocket_listening"]
            if transport == "audiosocket"
            else health["websocket_media"]["listening"]
            and health["websocket_media"]["modules_ready"]
            and health["websocket_media"]["active_connections"] == 0
            and health["websocket_media"]["pending_calls"] == 0
        )
        and all(
            health[key] == 0
            for key in (
                "active_calls",
                "active_sessions",
                "pending_timers",
                "asterisk_channels",
            )
        )
        and "0 active channels" in ast("core show channels count").splitlines()
        and [
            line.split()[0]
            for line in ast("bridge show all").splitlines()
            if line.strip() and not line.startswith("No ethernet interface")
        ]
        == ["Bridge-ID"]
    )


def history():
    with closing(sqlite3.connect("file:/app/data/call_history.db?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        return {r["id"]: dict(r) for r in db.execute("SELECT * FROM call_records")}


async def speech(pcm=None):
    key = uuid.uuid4().hex
    cls = LocalTTSAdapter if pcm is None else LocalSTTAdapter
    adapter = cls("pilot", None, LocalProviderConfig(), {"mode": "tts" if pcm is None else "stt"})
    try:
        if pcm is None:
            options = {"format": {"encoding": "linear16", "sample_rate": 8000}}
            chunks = adapter.synthesize(key, "Blue is the color of my bicycle.", options)
            data = b"".join([chunk async for chunk in chunks])
            if not 8000 < len(data) < 128000:
                raise ValueError("invalid fixture duration")
            return data
        return (await adapter.transcribe(key, pcm, 8000, {})).lower()
    finally:
        await adapter.close_call(key)


async def send(writer, samples):
    start = time.monotonic()
    for index in range(0, len(samples), 320):
        await asyncio.sleep(max(0, start + index / 16000 - time.monotonic()))
        writer.write(b"\x10\x01\x40" + samples[index : index + 320].ljust(320, b"\0"))
        await writer.drain()


async def receive(reader, result, stage, word=None):
    data = bytearray()
    start = time.monotonic()
    last = start
    voiced = 0
    gap = 0
    while len(data) < 160000:
        try:
            header = await asyncio.wait_for(reader.readexactly(3), 0.9 if voiced >= 9600 else 9)
        except asyncio.TimeoutError:
            if voiced < 9600:
                raise
            break
        kind, size = struct.unpack("!BH", header)
        if kind != 16 or size == 0 or size % 2:
            raise ValueError("unexpected caller frame")
        packet = await reader.readexactly(size)
        data.extend(packet)
        now = time.monotonic()
        if not word:
            if marker_detected(bytes(data[-48000:]), 8000):
                return True
            continue
        frames = np.frombuffer(packet, "<i2").astype(float)
        if np.sqrt(np.mean(frames**2)) > 150:
            if voiced == 0:
                result[stage + "_first_ms"] = round((now - start) * 1000)
            else:
                gap = max(gap, now - last)
            last = now
            voiced += size
        if voiced >= 9600 and now - last > 0.8:
            break
        if voiced >= 9600 and now - start > 9:
            break
    if not word or voiced < 9600:
        return False
    result[stage + "_voiced_ms"] = voiced // 16
    result[stage + "_max_gap_ms"] = round(gap * 1000)
    result[stage + "_clipped"] = int(
        np.count_nonzero(np.abs(np.frombuffer(data, "<i2").astype(int)) >= 32760)
    )
    return matches(word, await speech(bytes(data)))


def matches(word, transcript):
    # An echo of the caller saying "blue bicycle" cannot prove a reply.
    words = re.findall(r"[a-z]+", transcript.lower())
    return word in words and (word != "bicycle" or re.search(r"\bpick ?up\b", " ".join(words)) is not None)


async def listen(reader, writer, result, stage, word):
    # app_audiosocket ends a connection after two seconds of inactivity.
    keepalive = asyncio.create_task(send(writer, SILENCE * 1500))
    try:
        return await receive(reader, result, stage, word)
    finally:
        keepalive.cancel()
        await asyncio.gather(keepalive, return_exceptions=True)


async def exercise(control, result):
    result["stage"] = "prepare"
    sample = marker_pcm(8000) if control else await speech()
    answered = asyncio.get_running_loop().create_future()

    def connected(reader, writer):
        if answered.done():
            writer.close()
        else:
            answered.set_result((reader, writer))

    server = await asyncio.start_server(connected, "127.0.0.1", 19870)
    async with server:
        result["stage"] = "answer"
        start = time.monotonic()
        target = "7001" if control else "7002"
        ast(f"channel originate PJSIP/pilot/sip:{target}@127.0.0.1:5060 extension s@synthetic-out")
        reader, writer = await asyncio.wait_for(answered, 5)
        try:
            if await reader.readexactly(19) != b"\x01\x00\x10" + UUID.bytes:
                raise ValueError("unexpected caller")
            result["answered"] = True
            result["answer_ms"] = round((time.monotonic() - start) * 1000)
            if control:
                result["stage"] = "marker"
                await send(writer, SILENCE * 10 + sample + SILENCE * 10)
                result["marker"] = await receive(reader, result, "marker")
                if not result["marker"]:
                    return
            else:
                result["stage"] = "greeting"
                result["greeting"] = await listen(reader, writer, result, "greeting", "garden")
                if not result["greeting"]:
                    return
                result["stage"] = "caller"
                await send(writer, SILENCE * 10 + sample + SILENCE * 40)
                result["stage"] = "reply"
                result["reply"] = await listen(reader, writer, result, "reply", "bicycle")
                if not result["reply"]:
                    return
            result["stage"] = "hangup"
        finally:
            writer.close()
            await writer.wait_closed()


def grade(result, rows):
    """Keep caller observations independent from what the engine says it sent."""
    result["rows"] = len(rows)
    if result["control"]:
        if rows:
            return "unexpected_history"
        if not result.get("marker"):
            return "marker" if result["stage"] == "hangup" else result["stage"]
    else:
        if len(rows) != 1:
            return "history" if result.get("reply") else result["stage"]
        row = rows[0]
        stages = {s.name: s.status for s in compute_stages(row)}
        result.update(call_id=row["call_id"], outcome=row["outcome"], stages=stages)
        if row["provider_name"] != "local_hybrid" or row["context_name"] != "default":
            return "route"
        turns = json.loads(row["conversation_history"] or "[]")
        users = [t["content"] for t in turns if t["role"] == "user"]
        recognized = len(users) == 1 and "blue" in re.findall(r"[a-z]+", users[0].lower())
        for name in (
            "reached",
            "greeting",
            "caller_audio",
            "speech_recognised",
            "reply_generated",
            "reply_spoken",
            "hangup",
        ):
            if stages[name] != "ok":
                return name
            if name == "greeting" and not result.get("greeting"):
                return "received_greeting"
            if name == "speech_recognised" and not recognized:
                return "recognized_word"
            if name == "reply_spoken" and not result.get("reply"):
                return "received_reply"
        if (
            json.loads(row["tool_calls"] or "[]") != []
            or stages["tools"] != "not_applicable"
            or stages["transfer"] != "not_applicable"
        ):
            return "unexpected_action"
        if row["outcome"] != "completed":
            return "outcome"
    if not result["clean"]:
        return "cleanup"
    if "error" in result or result["stage"] != "hangup":
        return result["stage"]
    return "passed"


def receipt(record):
    line = json.dumps(record)
    with Path("logs/receipts.jsonl").open("a") as stream:
        stream.write(line + "\n")
    print(line, flush=True)


async def settle(transport):
    for _ in range(12):
        await asyncio.sleep(0.5)
        if idle(transport):
            snapshot = history()
            await asyncio.sleep(0.7)
            if idle(transport) and history() == snapshot:
                return snapshot
    return None


async def attempt(control):
    result = dict(id=uuid.uuid4().hex, control=control, start=time.time(), stage="preflight", clean=False)
    receipt({"starting": result["id"]})
    start = time.monotonic()
    try:
        config = CONFIG.read_bytes()
        c = yaml.safe_load(config)
        transport = c["audio_transport"]
        result.update(
            transport=transport,
            config=hashlib.sha256(config).hexdigest(),
            talk_detect=c["barge_in"]["pipeline_talk_detect_enabled"],
        )
        if not idle(transport):
            raise RuntimeError("unhealthy or busy")
        before = history()
        try:
            await asyncio.wait_for(exercise(control, result), 8 if control else 35)
        except Exception as exc:
            result["error"] = type(exc).__name__
        finally:
            after = await settle(transport)
            if after is not None:
                result["clean"] = all(after.get(key) == value for key, value in before.items())
                result["stage"] = grade(result, [after[k] for k in after.keys() - before.keys()])
            elif result["stage"] == "hangup":
                result["stage"] = "cleanup"
    except Exception as exc:
        result["observation_error"] = type(exc).__name__
        result["clean"] = False
    finally:
        result["ms"] = round((time.monotonic() - start) * 1000)
        receipt(result)
    return result["stage"] == "passed" and result["clean"]


async def main():
    from prepare import check_sandbox

    check_sandbox()
    for control, count in ((True, 10), (False, 3)):
        for _ in range(count):
            if not await attempt(control):
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

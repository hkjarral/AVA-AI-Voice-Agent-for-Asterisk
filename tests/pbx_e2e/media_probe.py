"""Run only inside the fixture's isolated network namespace, with synthetic config."""

import asyncio
from contextlib import suppress
import json
import os
import sys
from types import SimpleNamespace as NS

from src.ari_client import ARIClient
from src.audio.transports.legacy import AudioSocketRuntime, ExternalMediaRuntime
from src.core.session_store import SessionStore


async def main():
    store = SessionStore()
    tests = store.pbx_selftests
    client = ARIClient("fixture-control", "fixture-only", "http://127.0.0.1:8088/ari", "ava-fixture")

    async def entered(event):
        tests.stasis(event["channel"])

    async def noop(*args):
        pass

    async def pcm(call_id, ssrc, chunk):
        tests.receive(call_id, chunk, 16000)

    async def socket_uuid(conn, value):
        return tests.bind_socket(conn, value)

    async def socket_audio(conn, frame):
        tests.receive(conn, frame.payload, frame.sample_rate)

    config = NS(
        asterisk=NS(app_name="ava-fixture"),
        external_media=NS(rtp_host="127.0.0.1", rtp_port=18220, codec="ulaw", sample_rate=16000),
        audiosocket=NS(host="127.0.0.1", port=18221, format="slin16"),
    )
    client.on_event("StasisStart", entered)
    await client.connect()
    listener = asyncio.create_task(client.start_listening())
    results = {}
    try:
        for runtime in (
            ExternalMediaRuntime(
                config,
                on_pcm=pcm,
                on_aux=noop,
                port_range=(18220, 18220),
                allowed_remote_hosts=["127.0.0.1"],
            ),
            AudioSocketRuntime(
                config,
                on_uuid=socket_uuid,
                on_audio=socket_audio,
                on_disconnect=noop,
                on_dtmf=noop,
                on_aux=noop,
            ),
        ):
            if sys.argv[1:] and sys.argv[1:] != [runtime.kind]:
                continue
            await runtime.start()
            try:
                engine = NS(ari_client=client, call_media_lifecycle=NS(runtime=runtime))
                run_id = tests.start(engine, "desk")
                if sys.argv[1:] == [runtime.kind]:
                    # Abruptly lose the entire engine process with media already in
                    # Stasis. Bypass all Python cleanup, including ARI DELETE requests.
                    async with asyncio.timeout(15):
                        await tests.current.media_entered.wait()
                    assert tests.current.arrived.is_set()
                    print('RESULT {"route_and_media_entered":true}', flush=True)
                    os._exit(0)
                await tests.wait()
                report = tests.get(run_id)
                assert report["cleanup"]["status"] == "pass", report["cleanup"]["detail"]
                results[runtime.kind] = [
                    report["route_reached"]["status"],
                    report["test_audio_exchanged"]["status"],
                ]
                print(
                    "OBSERVATION",
                    runtime.kind,
                    report["route_reached"],
                    report["test_audio_exchanged"],
                    flush=True,
                )
            finally:
                await runtime.stop()
    finally:
        await client.disconnect()
        listener.cancel()
        with suppress(asyncio.CancelledError):
            await listener
    print("RESULT " + json.dumps(results), flush=True)


asyncio.run(main())
